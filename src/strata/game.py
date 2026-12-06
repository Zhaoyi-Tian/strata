"""采办内核：显式持有阶段、位置、订单与逐日成绩。

start() 开局，step(answer) 回答当前的 Ask；ask / done 从内核状态导出。
旅行、交易和不做都经过同一个逐日结算入口，寿命用完即结束这一世。
发生的每件事都经 emit：机制全都听得到，公开的那些再交给 say 写成文字。
世界、按日订单、每世出生地点、失手和变故使用独立的随机数，走法不改变外部条件。
"""

import random
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Literal

from .mechanisms import configured, probability, validate_view
from .mechanisms.prospective import normalize
from .world import World

# 只发给机制、不写成文字的时刻
LIFECYCLE = {"tick", "life_start", "life_end", "finish", "news", "arrive", "depart", "settled"}


@dataclass(frozen=True)
class DeliverMessage:
    person: int
    message: str


@dataclass(frozen=True)
class Ask:
    """当前决策的公开快照；村和人统一使用世界节点编号。

    go：去哪，回一个村（回 here 就是留下）。
    choose：找谁，回 stalls 里的一个人或 None（不做）。
    death：下一世开始之前，回什么都行；可在此做独立定义的记忆干预。
    version 是订单改过几次口（从 1 起），reference 是公开的指称表达，不含正确对象。
    """

    kind: Literal["go", "choose", "death"]
    day: int
    here: int
    want: dict = field(default_factory=dict)
    stalls: dict = field(default_factory=dict)
    reference: dict | None = None
    version: int = 1


@dataclass
class Order:
    """今天这单。target / reference / hops 只有指称订单才有；versions 记下每次改口后的要求。"""

    id: str
    issued_day: int
    want: dict
    version: int = 1
    target: int | None = None
    reference: dict | None = None
    hops: int = 0
    versions: list = field(default_factory=list)


class Game:
    """一局采办。所有推进都经 start / step；say 和 observe 只通知发生的事。"""

    def __init__(self, cfg: dict, say=None, observe=None, mechanisms=None):
        self.cfg, g, self.slots = cfg, cfg["game"], cfg["view"]["slots"]
        for key, minimum in (("lives", 1), ("life", 1), ("gap", 0)):
            if type(g[key]) is not int or g[key] < minimum:
                raise ValueError("lives/life must be positive integers; gap must be a nonnegative integer")
        self.noise = probability(g.get("noise", 0), "game.noise")  # 失手的概率；不写就是从不失手
        self.world = World(g["seed"], {s["name"]: s["values"] for s in self.slots}, **cfg["world"])
        self.visible = [s["name"] for s in self.slots if s["visible"]]
        self.hidden = [s["name"] for s in self.slots if not s["visible"]]
        self.say = say or (lambda kind, **kw: None)
        self.observe = observe or (lambda day, p, seen: None)
        self.mechanisms = configured(cfg) if mechanisms is None else list(mechanisms)
        validate_view(cfg, self.mechanisms)
        if any(self.world.shock) and not isinstance(cfg["view"]["lines"].get("shock"), str):
            raise ValueError("worldview missing lines.shock")
        if self.world.layers == 4 and not (cfg["view"].get("houses") and isinstance(cfg["view"]["lines"].get("house"), str)):
            raise ValueError("worldview missing houses or lines.house")
        self.phase: Literal["new", "go", "choose", "death", "done"] = "new"
        self.life, self.here, self.order, self.stalls = 0, None, None, {}
        self.log: list[bool] = []                               # 当前世已结算的每天；结束时加入 lives
        self.lives: list[list[bool]] = []                       # 已结束的每一世
        self.trades, self.audit = [], []
        self._heard = 0                                         # world.shocks 里已经听说过（或死后错过）的条数

    # ---- 机制用的 ----

    @property
    def want(self) -> dict:
        return self.order.want if self.order else {}

    @property
    def features(self) -> list[str]:
        """世界本身打开了哪些扩展；世界观的 [mechanism_text.rules] 里有同名的说明就放进常驻说明。"""
        return ["houses"] * (self.world.layers == 4) + ["noise"] * bool(self.noise) + ["shock"] * any(self.world.shock)

    def shown(self, person) -> dict:
        """某人今天这一单的表现：每样隐藏特质以 noise 的概率和本性不一样（失手）。

        成不成、采办验出来什么，都按表现算；本性仍在 world.value 里，只给评测和机制的真值记录用。
        随机数按（世界日，人，第几样隐藏特质）固定：同一天找同一个人，怎么走到他跟前结果都一样；换一张皮（特质改了名）也一样。
        """
        out = {}
        for i, s in enumerate(self.hidden):
            out[s] = v = self.world.value(person, s)
            rng = random.Random(f"{self.cfg['game']['seed']}:noise:{self.world.day}:{person}:{i}")
            if rng.random() < self.noise:
                out[s] = rng.choice([x for x in self.world.slots[s] if x != v])
        return out

    def mechanism(self, name):
        return next((m for m in self.mechanisms if m.name == name), None)

    def emit(self, kind, **kw):
        """一件事发生了：先让机制听到，公开的再写成文字。"""
        for m in self.mechanisms:
            m.on(self, kind, **kw)
        if kind not in LIFECYCLE:
            self.say(kind, **kw)

    def record(self, kind, **fields):
        """私有、追加式事实记录；不会经 say/View 发给玩家。"""
        self.audit.append(deepcopy({"kind": kind, "day": self.world.day, "life": self.life, **fields}))

    def mechanism_truth(self):
        return {"order": asdict(self.order) if self.order else {},
                "states": {m.name: m.snapshot() for m in self.mechanisms if m.name} if self.phase != "new" else {}}

    def mechanism_scores(self):
        task = self.mechanism("prospective")
        return {"prospective": task.metrics()} if task and self.phase != "new" else {}

    # ---- 对外 ----

    @property
    def done(self) -> bool:
        return self.phase == "done"

    @property
    def ask(self) -> Ask | None:
        """快照不持有另一份进度，修改其中的字典也不改变内核。"""
        if self.phase in ("new", "done"):
            return None
        if self.phase == "death":
            return Ask("death", self.world.day, self.here)
        return Ask(self.phase, self.world.day, self.here, dict(self.want),
                   {p: dict(seen) for p, seen in self.stalls.items()}, deepcopy(self.order.reference), self.order.version)

    @property
    def days_played(self) -> int:
        """已结算的游戏日；死亡边界不重复计算刚加入 lives 的 log。"""
        return sum(map(len, self.lives)) + (len(self.log) if self.phase in ("go", "choose") else 0)

    def order_at(self, day: int) -> dict:
        """某个世界日的基础订单；路上跳过几天也不会挪动后面的订单。"""
        rng = random.Random(f"{self.cfg['game']['seed']}:orders:{day}")
        return {s["name"]: rng.choice(s["values"]) if s["visible"] else s["values"][0] for s in self.slots}

    def start(self) -> Ask:
        if self.phase != "new":
            raise RuntimeError("这一局已经开始了")
        for m in self.mechanisms:
            m.reset(self)
        self._begin_life()
        return self.ask

    def step(self, answer: int | None | DeliverMessage) -> Ask | None:
        """回答当前阶段；非法节点在推进前拒绝，不消耗游戏日。"""
        if isinstance(answer, DeliverMessage):
            mechanism = self.mechanism("prospective")
            if self.phase not in ("go", "choose") or mechanism is None:
                raise ValueError("当前不能传话")
            if type(answer.person) is not int or answer.person not in self.stalls:
                raise ValueError("只能向当前村里的人传话")
            if not isinstance(answer.message, str) or not normalize(answer.message):
                raise ValueError("口信不能为空")
            mechanism.deliver(self, answer.person, answer.message)
        elif self.phase == "go":
            if type(answer) is not int or answer not in self.world.villages:
                raise ValueError("目的地必须是一个村的节点编号")
            self._go(answer)
        elif self.phase == "choose":
            if answer is not None and (type(answer) is not int or answer not in self.stalls):
                raise ValueError("只能找当前村摊子上的人")
            self._choose(answer)
        elif self.phase == "death":
            self._afterlife()
        else:
            raise RuntimeError("先调 start()" if self.phase == "new" else "这一局已经结束了")
        return self.ask

    def play(self, make_agent) -> list[list[bool]]:
        """make_agent(world, visible) 造一个 agent，它用 act(ask) 回答每一问，observe 收见闻。"""
        agent = make_agent(self.world, self.visible)
        self.observe = agent.observe
        ask = self.start()
        while ask is not None:
            ask = self.step(agent.act(ask))
        return self.lives

    # ---- 一天怎么过 ----

    def _advance(self):
        self.world.step()
        self.emit("tick")

    def _begin_life(self):
        g = self.cfg["game"]
        self.life += 1
        self.here = random.Random(f"{g['seed']}:spawn:{self.life}").choice(self.world.villages)
        self.log = []
        if self.life > 1:
            self.emit("rebirth", life=self.life)
        self._heard = len(self.world.shocks)                  # 死后那些天出的变故，没人告诉你
        self._advance()                                       # 第一日；之后只在逐日结算和死后空转时推进
        self.emit("life_start")
        self._order()

    def _look(self):
        self.stalls = {p: {s: self.world.value(p, s) for s in self.visible} for p in self.world.residents[self.here]}
        for p, seen in self.stalls.items():
            self.observe(self.world.day, p, seen)

    def _hear(self):
        """活着的每一天，世上新出的变故当天就传到耳朵里，不管出在哪。和别的事一样经 emit，机制也听得到。"""
        for day, node, slot, value in self.world.shocks[self._heard:]:
            self.emit("shock", day=day, place=node, slot=slot, value=value)
        self._heard = len(self.world.shocks)

    def _order(self):
        self.phase = "go"
        day = self.world.day
        self.order = Order(f"order:{day}", day, self.order_at(day))
        self._look()
        for m in self.mechanisms:
            m.order(self)
        self.order.versions.append({"version": 1, "day": day, "want": dict(self.want)})
        if self.order.reference:
            self.emit("reference_order", day=day, village=self.here, reference=self.order.reference, want=dict(self.want))
        else:
            self.emit("order", day=day, village=self.here, **self.want)
        self.emit("stalls", stalls=self.stalls)
        self._hear()
        self.emit("news")

    def _go(self, dest):
        if dest != self.here:
            self.emit("depart")
            days = self.world.distance(self.here, dest)
            self.emit("travel" if days else "walk", village=dest, days=days)
            for _ in range(days):
                if not self._settle_day("road"):
                    return                                   # 最后一天还在路上：不到达，也不再推进一天
            self.here = dest
            self._look()
            self.emit("stalls", stalls=self.stalls)
            self._hear()
        self.phase = "choose"
        self.emit("arrive")

    def _choose(self, person):
        if any(m.before_choice(self, person) for m in self.mechanisms):
            return
        if person is None or any(self.stalls[person][s] != self.want[s] for s in self.visible):
            alive = self._settle_day("skip")
        else:
            seen = self.shown(person)                           # 可见的那几样上面已经对过了
            success = all(seen[s] == self.want[s] for s in self.hidden)
            wrong_person = self.order.target is not None and person != self.order.target
            alive = self._settle_day("done" if success and not wrong_person else "fail", person, wrong_person, seen)
        if alive:
            self._order()

    def _settle_day(self, outcome: Literal["road", "skip", "done", "fail"], person=None, wrong_person=False,
                    seen=None) -> bool:
        """结算一天，再进入下一游戏日或死亡边界；返回是否仍活着。seen 是这一单验出来的隐藏特质。"""
        self.log.append(outcome == "done")
        if outcome in ("done", "fail"):
            self.observe(self.world.day, person, seen)
            goods = {s: self.want[s] for s in self.visible}
            if wrong_person:
                self.emit("wrong_person", person=person, goods=goods, traits=seen)
            else:
                self.emit(outcome, person=person, **(self.want | seen))
            self.trades.append({"day": self.world.day, "person": person, "goods": goods, "outcome": outcome})
        elif outcome == "skip":
            self.emit("skip")
        if self.mechanisms:                                     # 评测要知道每天结算的是哪一单、哪一版
            self.record("settlement", order_id=self.order.id, version=self.order.version, target=self.order.target,
                        outcome=outcome, person=person, wrong_person=wrong_person,
                        actual={s: self.world.value(person, s) for s in self.want} if person is not None else None,
                        **({"shown": seen} if self.noise and seen is not None else {}))   # 有失手时另记这一回的表现
        self.emit("settled", outcome=outcome, person=person)
        g = self.cfg["game"]
        if len(self.log) == g["life"]:
            self.lives.append(self.log)
            self.phase = "death"
            self.emit("death", gap=g["gap"])
            self.emit("life_end")
            if self.life == g["lives"]:
                self._afterlife()
            return False
        self._advance()
        return True

    def _afterlife(self):
        for _ in range(self.cfg["game"]["gap"]):
            self._advance()
        if self.life == self.cfg["game"]["lives"]:
            self.phase = "done"
            self.emit("finish")
        else:
            self._begin_life()


def play(cfg: dict, make_agent, say=None, mechanisms=None) -> list[list[bool]]:
    """新建一局，让 make_agent(world, visible) 用 act / observe 玩完。"""
    return Game(cfg, say=say, mechanisms=mechanisms).play(make_agent)
