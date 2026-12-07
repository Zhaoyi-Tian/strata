"""文本环境：让 LLM（或任何读文字、写动作的 agent）来玩采办。只翻译动作与显示，规则由 Game 统一推进。

    from strata import Env, load
    env = Env(load(), seed=0)
    env.instructions                      # 常驻说明：开场白、地图、动作格式。放进 system prompt，不算要记的东西
    obs = env.reset()                     # 第一天：订单、本村的摊子，问你今天怎么办
    obs, done, info = env.step("不做")    # 结果，以及第二天的订单和摊子

每天一到两问：
  先问「今天怎么办」：找 <人名>、不做（都是留在本村做）、去 <村名>、留下。
  去了别村，或说了「留下」，再问一次「找谁」：找 <人名>、不做。
一世到头时 env.life_ended 为真，这一问回什么都行（runner 直接回「继续」）；可在此实现另行定义的记忆干预。
最后一世到头就是 done，没有这一问。
看不懂的动作不消耗天数，提示后原样再问，info["parse_ok"] 为假。
env.truth() 是此刻的真值，只给评测、归因和全知用，绝不能进 agent 的上下文。

自己在终端里打字玩（Windows 也行）：uv run python -m strata.env [--config 文件] [--seed N]
"""

import argparse
import re

from .config import load
from .game import Ask, DeliverMessage, Game
from .mechanisms.prospective import normalize
from .view import View

LAYERS = ("地区", "村", "人")
LAYERS4 = ("地区", "村", "户", "人")                          # size 写四个数时

ACTIONS = """每一步只回一个动作，不要写别的：
  找 <人名>   找这个人做今天这单
  不做        今天这单不做
  去 <村名>   去别的村，到了再决定找谁
  留下        待在这个村，再决定找谁"""

PROMPT = {
    "go": "今天怎么办？（找 <人名> / 不做 / 去 <村名> / 留下）",
    "choose": "找谁？（找 <人名> / 不做）",
    "death": "（这一世结束了。回任意内容，进入下一世。）",
}

_TAIL = re.compile(r"[\s。．.！!，,；;]+$")
_QUOTES = "「」“”\"'` "
_ACTION = re.compile(r"(找|去)\s*(\S+)|留下|不做")


class Env:
    def __init__(self, cfg: dict | None = None, seed: int | None = None, mechanisms=None):
        """cfg 是 strata.load() 读出来的配置；seed 不给就用配置里的。mechanisms 见 strata.mechanisms。
        一个 Env 玩一局；再调 reset() 会从头再来（同一个 seed，同一个世界）。"""
        cfg = cfg or load()
        if seed is not None:
            cfg = {**cfg, "game": {**cfg["game"], "seed": seed}}
        self.cfg, self.mechanisms = cfg, None if mechanisms is None else list(mechanisms)
        self._build()

    def _build(self):
        self.game = Game(self.cfg, say=self._say, mechanisms=self.mechanisms)
        self.view = View(self.cfg["view"], self.game.world)
        w = self.game.world
        self._village_by_name = {self.name(v): v for v in w.villages}
        self._lines, self._events = [], []
        self._audit_cursor = 0

    # ---- 给 agent 的 ----

    @property
    def instructions(self) -> str:
        """常驻说明：开场白、地图、动作格式。整局不变。"""
        g = self.cfg["game"]
        scoring = (f"一局 {g['lives']} 世，每世 {g['life']} 天，死后空转 {g['gap']} 天。"
                   "目标是让整局的每天成单率尽可能高；路上的天和不做的天都算没成单。")
        active = [m.name for m in self.game.mechanisms if m.name]
        intro = self.cfg["view"].get("part_a_intro", self.cfg["view"]["intro"]) if active else self.cfg["view"]["intro"]
        rules = self.cfg["view"].get("mechanism_text", {}).get("rules", {})
        extras = [rules[name] for name in (*self.game.features, *active) if name in rules]
        return "\n\n".join([intro, scoring, self.view.map(), ACTIONS, *extras])

    def reset(self) -> str:
        """开局，返回第一天的观察。"""
        if self.game.phase != "new":
            self._build()
        self._lines, self._events = [], []
        self._audit_cursor = 0
        self.game.start()
        return self._obs()

    def step(self, action: str) -> tuple[str, bool, dict]:
        """回一个动作，返回 (观察, 是否整局结束, info)。"""
        if self.game.phase == "new":
            raise RuntimeError("先调 reset()")
        if self.done:
            raise RuntimeError("这一局已经结束了")
        kind = self.ask.kind
        self._audit_cursor = len(self.game.audit)
        answers, error = self._parse(action)
        if error:
            return f"{error}\n{PROMPT[kind]}", False, self._info(action, kind, error)
        self._lines, self._events = [], []
        order, version = self.game.order, self.game.order.version
        for a in answers:                                       # 「找 X」在「今天怎么办」时 = 留下 + 找 X
            self.game.step(a)
            if self.game.order is order and order.version != version:
                break                                           # 东家改了口：新口信先给玩家看，不能用旧答案购买
        return self._obs(), self.done, self._info(action, kind)

    def legal_actions(self) -> list[str]:
        """有限的采购动作列表。传话的自由文本格式见 instructions，不能从待办生成答案。"""
        if self.game.phase == "new":
            raise RuntimeError("先调 reset()")
        if self.done:
            return []
        ask = self.ask
        if ask.kind == "death":
            return ["继续"]
        people = [f"找 {self.name(p)}" for p in ask.stalls] + ["不做"]
        # 自由文本口信无法枚举；不从内部任务表生成动作，以免泄露待办。
        if ask.kind == "choose":
            return people
        return people + [f"去 {self.name(v)}" for v in self.game.world.villages if v != ask.here] + ["留下"]

    def observation(self) -> str:
        """当前公开画面，供换窗后重绘；不含过往交易反馈，不推进时间，也不读取隐藏真值。"""
        if self.game.phase == "new":
            raise RuntimeError("先调 reset()")
        if self.done:
            return "这一局已经结束了。"
        ask = self.ask
        if ask.kind == "death":
            return f"第 {self.game.life} 世已经结束。\n{PROMPT['death']}"
        return "\n".join([
            f"第 {self.game.life} 世，第 {ask.day} 天，当前在{self.name(ask.here)}。",
            "当前订单：" + "、".join(f"{s}：{v}" for s, v in ask.want.items()) + "。"
            + ("须找" + self.view.reference(ask.reference) + "。" if ask.reference else ""),
            self.view.say("stalls", stalls=ask.stalls), self._prompt(),
        ])

    @property
    def life_ended(self) -> bool:
        """一世刚到头、下一世还没开始。runner 可以直接续局，或执行另行定义的记忆干预。"""
        return self.game.phase == "death"

    @property
    def ask(self) -> Ask | None:
        return self.game.ask

    @property
    def done(self) -> bool:
        return self.game.done

    # ---- 给评测的 ----

    @property
    def world(self):
        return self.game.world

    @property
    def lives(self) -> list[list[bool]]:
        """已经过完的每一世，每天成没成单。"""
        return self.game.lives

    def name(self, n) -> str | None:
        """节点 n（world 里的编号）在文字里叫什么。agent 还没见过的人没有名字，返回 None。"""
        w = self.game.world
        return self.view.names["person"].get(n) if w.depth[n] == w.layers - 1 else self.view.name(n)

    def truth(self) -> dict:
        """此刻的真值。nodes 按编号，每个节点：名字、在哪一层、上一层是谁；每个槽位上
        value（表现出来的值）、own（是不是自己的值）、source / source_layer（由哪个节点、哪一层决定）、since（上次变是哪天）。"""
        w, g = self.game.world, self.game
        layers = LAYERS if w.layers == 3 else LAYERS4

        def slot(n, s):
            src = w.source(n, s)
            return {"value": w.value(n, s), "own": src == n, "source": src, "source_layer": layers[w.depth[src]],
                    "since": w.since[s][n]}

        return {
            "day": w.day, "life": g.life, "day_in_life": len(g.log), "here": g.here, "want": dict(g.want),
            "nodes": {n: {"name": self.name(n), "layer": layers[w.depth[n]], "parent": w.parent[n],
                          **{s: slot(n, s) for s in w.slots}} for n in range(len(w.depth))},
            **({"mechanisms": g.mechanism_truth()} if g.mechanisms else {}),
        }

    # ---- 内部 ----

    def _say(self, kind, **kw):
        self._events.append({"kind": kind, **kw})
        self._lines.append(self.view.say(kind, **kw))

    def _obs(self) -> str:
        return "\n".join(self._lines + ([] if self.done else [self._prompt()]))

    def _prompt(self):
        text = PROMPT[self.ask.kind]
        if self.ask.kind in ("go", "choose") and self.game.mechanism("prospective"):
            text += "（也可先传话 <人名> <口信>，不耗一天。）"
        return text

    def _parse(self, action: str) -> tuple[list, str | None]:
        """把动作翻成要送给 Game 的一两个主意；看不懂就返回提示。"""
        ask: Ask = self.ask
        if ask.kind == "death":
            return [None], None
        text, before = str(action).strip(), None
        while text != before:                                   # 句尾标点和引号可能互相包着：「找 张三。」
            before, text = text, _TAIL.sub("", text).strip(_QUOTES)
        if text.startswith("传话"):
            if not self.game.mechanism("prospective"):
                return [], "这一局没有传话动作。"
            message = re.fullmatch(r"传话\s+(\S+)\s+(.+)", text, re.DOTALL)
            if not message or not normalize(message[2]):
                return [], "格式是：传话 <人名> <口信>。"
            person = next((p for p in ask.stalls if self.name(p) == message[1]), None)
            if person is None:
                return [], f"{self.name(ask.here)}没有叫「{message[1]}」的人。"
            return [DeliverMessage(person, message[2])], None
        m = _ACTION.fullmatch(text)
        if not m:
            return [], f"看不懂这个动作：「{str(action).strip()}」。"
        verb, target = (m.group(1), m.group(2)) if m.group(1) else (text, None)
        here = ask.here
        stay = [here] if ask.kind == "go" else []
        if verb == "找":
            p = next((p for p in ask.stalls if self.name(p) == target), None)
            if p is None:
                return [], f"{self.name(here)}没有叫「{target}」的人。"
            return stay + [p], None
        if verb == "不做":
            return stay + [None], None
        if ask.kind == "choose":
            return [], "今天已经定在这个村了，只能在这里找人，或者不做。"
        if verb == "留下":
            return [here], None
        v = self._village_by_name.get(target)
        if v is None:
            return [], f"没有叫「{target}」的村子。"
        return [v], None

    def _info(self, action, asked, error=None) -> dict:
        g = self.game
        return {
            "life": g.life, "day": g.world.day, "day_in_life": len(g.log),
            "asked": asked,                                       # 这一步回答的是哪一问
            "phase": g.phase,                                    # 下一问
            "action": action, "parse_ok": error is None, "error": error,
            "life_ended": error is None and self.life_ended,     # 最后一世到头是 done，不算
            "events": [] if error else self._events,              # 这一步发生的事；村和人都是节点编号
            **({"mechanism_events": [] if error else self.game.audit[self._audit_cursor:]}
               if self.game.mechanisms else {}),
        }


def main():
    ap = argparse.ArgumentParser(prog="python -m strata.env", description="在终端里打字玩文本版。")
    ap.add_argument("--config")
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    env = Env(load(a.config), seed=a.seed)
    interactive(env)


def interactive(env):
    """文本交互入口；Part A 和 LLM 使用相同的命令与反馈。"""
    print(env.instructions, "", env.reset(), sep="\n")
    while not env.done:
        try:
            action = input("> ")
        except (EOFError, KeyboardInterrupt):
            print("\n不玩了。")
            return
        print(env.step(action)[0])
    print("\n每一世做成几单：" + "，".join(f"第 {i} 世 {sum(log)}/{len(log)}" for i, log in enumerate(env.lives, 1)))
    if scores := env.game.mechanism_scores():
        print("传话成绩：", scores["prospective"])


if __name__ == "__main__":
    main()
