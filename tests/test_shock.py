import unittest

from strata import Env, Game, World, load
from strata.config import ROOT

CFG = load()
SLOTS = {s["name"]: s["values"] for s in CFG["view"]["slots"]}


def world(seed=0, shock=(0.01, 0.02)):
    return World(seed, SLOTS, **{**CFG["world"], "shock": shock})


def config(seed=0, shock=(0.01, 0.05), **game):
    return {**CFG, "world": {**CFG["world"], "shock": list(shock)},
            "game": {**CFG["game"], "seed": seed, "lives": 3, "life": 30, "gap": 50, **game}}


def heard(cfg, far: bool):
    """玩一局，返回（听到的变故，活着的那些世界日，世界）。far：每天都翻山去别的地区。"""
    said, alive = [], set()
    game = Game(cfg, say=lambda kind, **kw: said.append((kw["day"], kw["place"], kw["slot"], kw["value"], game.world.day))
                if kind == "shock" else None)
    ask = game.start()
    while ask is not None:
        alive.add(ask.day)
        if ask.kind == "go":
            answer = next(v for v in game.world.villages if game.world.distance(ask.here, v)) if far else ask.here
        else:
            answer = None
        ask = game.step(answer)
    return said, alive, game.world


class TestShock(unittest.TestCase):
    def test_off_by_default(self):
        w = World(0, SLOTS, **CFG["world"])
        for _ in range(500):
            w.step()
        self.assertEqual(w.shocks, [])
        self.assertNotIn("变故", Env(CFG).instructions)

    def test_everyone_below_follows(self):
        """出变故那天：这个节点换成一个新值，底下所有节点都随它；since 记下真变了的那些。"""
        w, seen = world(), 0
        for _ in range(600):
            before = {s: [w.value(n, s) for n in range(len(w.depth))] for s in SLOTS}
            w.step()
            today, seen = w.shocks[seen:], len(w.shocks)
            for day, n, s, v in today:
                self.assertEqual(day, w.day)
                self.assertLess(w.depth[n], 2)                  # 只有地区和村出变故
                if sum(x[2] == s for x in today) > 1:
                    continue                                    # 同一天同一样特质出了两回，可能上下两层撞上，不查
                self.assertNotEqual(before[s][n], v)
                self.assertEqual({w.value(m, s) for m in w.below[n]}, {v})
                self.assertTrue(all(w.source(m, s) == n for m in w.below[n]))
                for m in w.below[n]:
                    if before[s][m] != v:
                        self.assertEqual(w.since[s][m], day)
        self.assertGreater(len(w.shocks), 20)
        self.assertEqual({w.depth[n] for _, n, _, _ in w.shocks}, {0, 1})
        self.assertEqual({s for _, _, s, _ in w.shocks}, set(SLOTS))

    def test_fixed_by_seed_day_node(self):
        def when(seed, shock):
            w = world(seed, shock)
            for _ in range(400):
                w.step()
            return w.shocks

        self.assertEqual(when(1, (0.01, 0.02)), when(1, (0.01, 0.02)))
        self.assertNotEqual(when(1, (0.01, 0.02)), when(2, (0.01, 0.02)))
        rare = {(day, n) for day, n, _, _ in when(1, (0.005, 0.01))}
        often = {(day, n) for day, n, _, _ in when(1, (0.02, 0.04))}
        self.assertTrue(rare and rare < often)                  # 调大概率只会多出几回，原来的那几回还在

    def test_bad_shock(self):
        for bad in ([0.1, 0.1, 0.1], [-0.1, 0], [0, 2], ["0.1", 0], [True, 0]):   # 人这一层不出变故
            self.assertRaises(ValueError, world, 0, bad)
        view = {**CFG["view"], "lines": {k: v for k, v in CFG["view"]["lines"].items() if k != "shock"}}
        self.assertRaises(ValueError, Game, {**config(), "view": view})            # 开了变故，世界观得有那句台词
        Game({**CFG, "view": view})                                                # 没开就不要求

    def test_news_reaches_the_living_same_day(self):
        """活着的每一天出的变故，当天听到、只听到一次，走法不影响；死后那些天出的，没人告诉。"""
        for far in (False, True):
            said, alive, w = heard(config(), far)
            self.assertTrue(all(day == today for day, *_, today in said))
            self.assertEqual([x[:4] for x in said], [x for x in w.shocks if x[0] in alive])
            self.assertTrue(said)
            self.assertTrue(any(x[0] not in alive for x in w.shocks))

    def test_text(self):
        cfg = load(ROOT / "config" / "shock.toml")
        self.assertEqual(cfg["world"]["shock"], [0.002, 0.01])
        self.assertIn("变故", Env(cfg).instructions)
        for path in (None, ROOT / "config" / "more-memory.toml"):    # 两份世界观：每样特质都有自己的说法
            base = load(path)
            self.assertEqual(set(base["view"]["mechanism_text"]["shocks"]), {s["name"] for s in base["view"]["slots"]})
            env = Env({**base, "world": {**base["world"], "shock": [0.05, 0.1]},
                       "game": {**base["game"], "lives": 3, "life": 30, "gap": 50}})
            obs, lines = env.reset(), []
            while not env.done:
                lines += [line for line in obs.splitlines() if "传来消息" in line]
                obs, _, _ = env.step("继续" if env.life_ended else "不做")
            self.assertTrue(lines)
            places = set(env.view.pools["region"]) | set(env.view.pools["village"])
            self.assertTrue(all(any(p in line for p in places) for line in lines))
            self.assertFalse(any("{" in line or "这件事上" in line for line in lines))

    def test_mechanisms_hear_it_and_keep_working(self):
        """变故经 emit 发出：机制听得到；五项机制全开也照常玩完，世界日历不变。"""
        from strata.mechanisms import Mechanism

        class Ear(Mechanism):
            name = ""

            def reset(self, game):
                self.heard = []

            def on(self, game, kind, **kw):
                if kind == "shock":
                    self.heard.append((kw["day"], kw["place"], kw["slot"], kw["value"]))

        ear, cfg = Ear(), config()
        said, alive, w = heard(cfg, far=False)
        game = Game(cfg, mechanisms=[ear])
        ask = game.start()
        while ask is not None:
            ask = game.step(ask.here if ask.kind == "go" else None)
        self.assertEqual(ear.heard, [x[:4] for x in said])
        on = {name: {**m, "enabled": True} for name, m in cfg["mechanisms"].items()}
        env = Env({**cfg, "mechanisms": on})
        text = [env.reset()]
        while not env.done:
            obs, _, info = env.step("继续" if env.life_ended else env.legal_actions()[0])
            self.assertTrue(info["parse_ok"])
            text.append(obs)
        self.assertEqual(env.world.shocks, w.shocks)                # 机制不挪动变故的随机数
        self.assertIn("传来消息", chr(10).join(text))


if __name__ == "__main__":
    unittest.main()
