import unittest

from strata import load, play
from strata.config import ROOT
from stratabench.agents import Inference
from stratabench.span import ThisLife, measure, recent

CFG = load()


def short(cfg=CFG, **game):
    return {**cfg, "game": {**cfg["game"], "lives": 3, "life": 30, "gap": 60, "seed": 3, **game}}


class TestSpan(unittest.TestCase):
    def test_remembering_everything_is_plain_inference(self):
        """窗口比整局还长，就和分层推断逐日相同：差别只来自记得多少，不来自别的。"""
        self.assertEqual(play(short(), recent(10 ** 6)), play(short(), Inference))

    def test_short_window_plays_differently(self):
        self.assertNotEqual(play(short(), recent(1)), play(short(), Inference))
        for bad in (0, -3, 2.5, True, "10"):
            self.assertRaises(ValueError, recent, bad)

    def test_window_drops_old_sightings(self):
        seen = []

        class Spy(recent(5)):
            def act(self, ask):
                out = super().act(ask)                          # 回答时信念已经按今天重算过
                seen.append((ask.day, [d for d, _, _ in self.seen]))
                return out

        play(short(), Spy)
        self.assertTrue(any(days for _, days in seen))
        for today, days in seen:
            self.assertTrue(all(today - 5 < d <= today for d in days), (today, days))

    def test_this_life_forgets_at_death(self):
        """第一世和分层推断逐日相同；死一次，信念清空。"""
        lives = play(short(), ThisLife)
        self.assertEqual(lives[0], play(short(), Inference)[0])
        self.assertNotEqual(lives, play(short(), Inference))
        cleared = []

        class Spy(ThisLife):
            def act(self, ask):
                out = super().act(ask)
                if ask.kind == "death":
                    cleared.append(all(not h.tracks for h in self.hier.values()))
                return out

        play(short(), Spy)
        self.assertEqual(cleared, [True, True])                 # 三世之间死两次；最后一世到头就收局，不再问

    def test_measure(self):
        got = measure(short(), [recent(10), ThisLife, Inference], seeds=2, early=10)
        self.assertEqual(list(got), ["近 10 天", "只记本世", "分层推断"])
        self.assertTrue(all(0 <= x <= 1 for pair in got.values() for x in pair))
        whole, head = measure(short(), [Inference], seeds=1, early=10)["分层推断"]
        lives = play(short(), Inference)
        self.assertEqual(whole, sum(map(sum, lives)) / 90)
        self.assertEqual(head, sum(sum(log[:10]) for log in lives[1:]) / 20)

    def test_slow_configs(self):
        """慢世界：只改时钟和两世的间隔，别的和原来一样；规则基线跑得起来。"""
        slow = load(ROOT / "config" / "slow.toml")
        self.assertEqual((slow["world"]["tau"], slow["game"]["gap"]), (100, 100))
        self.assertEqual({**slow["world"], "tau": 10}, CFG["world"])
        both, more = load(ROOT / "config" / "slow-more-memory.toml"), load(ROOT / "config" / "more-memory.toml")
        self.assertEqual({**both["world"], "tau": 10}, more["world"])
        self.assertEqual(both["view"], more["view"])
        for cfg in (slow, both):
            self.assertEqual(len(play(short(cfg), Inference)), 3)


if __name__ == "__main__":
    unittest.main()
