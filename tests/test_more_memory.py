import unittest

from strata import Env, load, play
from strata.config import ROOT
from stratabench.agents import Anyone, Inference

CFG = load(ROOT / "config" / "more-memory.toml")


def short(seed=0):
    return {**CFG, "game": {**CFG["game"], "seed": seed, "lives": 2, "life": 20, "gap": 100}}


class TestMoreMemory(unittest.TestCase):
    def test_config(self):
        self.assertEqual(CFG["world"]["size"], [3, 3, 8])
        hidden = [s["name"] for s in CFG["view"]["slots"] if not s["visible"]]
        self.assertEqual(hidden, ["守不守信", "货真不真"])

    def test_text_game_reveals_both_hidden_traits(self):
        env = Env(short())
        env.reset()
        deals = []
        while not env.done:
            obs, _, info = env.step("继续" if env.life_ended else env.legal_actions()[0])
            self.assertTrue(info["parse_ok"])
            deals += [line for line in obs.splitlines() if "回去一验" in line]
        self.assertTrue(deals)
        for line in deals:
            self.assertRegex(line, r"(守信|短秤)，(真货|掺假)")

    def test_part_a_mechanisms_run_on_this_world(self):
        """五项机制在两个隐藏特质的世界上也能开：台词齐全，传闻会说到「货真不真」，画面里没有漏掉的占位。"""
        base = load(ROOT / "config" / "default.toml")["view"]
        self.assertEqual(set(CFG["view"]["lines"]), set(base["lines"]))
        self.assertEqual(set(CFG["view"]["mechanism_text"]["rules"]), set(base["mechanism_text"]["rules"]))
        on = {name: {**m, "enabled": True} for name, m in CFG["mechanisms"].items()}
        on["rumor"]["rate"] = 1
        env = Env({**short(), "mechanisms": on})
        self.assertIn("掺假", env.instructions)
        text = [env.reset()]
        while not env.done:
            obs, _, info = env.step("继续" if env.life_ended else env.legal_actions()[0])
            self.assertTrue(info["parse_ok"])
            text.append(obs)
        text = chr(10).join(text)
        self.assertNotIn("{", text)
        self.assertIn("做买卖", text)                               # 两样隐藏特质的传闻各有各的说法
        self.assertIn("卖的货验出来是", text)
        self.assertEqual({e["slot"] for e in env.game.audit if e["kind"] == "rumor"}, {"守不守信", "货真不真"})

    def test_baselines_still_ordered(self):
        score = {make: sum(sum(log) for seed in range(3) for log in play(short(seed), make)) for make in (Anyone, Inference)}
        self.assertLess(score[Anyone], score[Inference])


if __name__ == "__main__":
    unittest.main()
