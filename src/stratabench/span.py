"""记忆跨度：这个世界里，记得久到底值多少分。

同一个分层推断，只许它用一部分见闻：最近 K 天的、或者只有这一世的，别的照旧。
和什么都记得的分层推断比，掉的分就是「记得更久」在这份配置里的价值。掉得少，说明旧见闻早就过期了，
清空上下文也不吃亏，这份配置分不出记忆方式的好坏；掉得多，才谈得上考长程记忆。

  uv run python -m stratabench.span --config config/slow.toml --seeds 10

recent(days)   只记最近 days 天的见闻（今天算第 1 天）
ThisLife       只记这一世的见闻，死一次忘一次
"""

import argparse
import random

from strata import load, play
from strata.mechanisms import configured

from .agents import Anyone, Inference, Oracle
from .hier import Hier


class ThisLife(Inference):
    name = "只记本世"

    def __init__(self, *a):
        super().__init__(*a)
        self.rng = random.Random(Inference.name)                # 打平时和分层推断掷同一串骰子，差别只来自记得多少

    def act(self, ask):
        if ask.kind == "death":                                 # 死了就全忘；下一世从头攒
            self.hier = {s: Hier(self.world, s) for s in self.world.slots}
        return super().act(ask)


def recent(days: int):
    """造一种采办：分层推断，但只记最近 days 天的见闻。"""
    if type(days) is not int or days < 1:
        raise ValueError("days must be a positive integer")

    class Recent(Inference):
        name = f"近 {days} 天"

        def __init__(self, *a):
            super().__init__(*a)
            self.rng = random.Random(Inference.name)            # 打平时和分层推断掷同一串骰子
            self.seen, self.today = [], None                    # 还没忘的见闻；信念是按哪一天重算的

        def prob(self, day, p, s, v):
            if self.today != day:                               # 隐马尔可夫没法撤回一条见闻，过了一天就从头重放
                self.today = day
                self.seen = [x for x in self.seen if x[0] > day - days]
                self.hier = {s: Hier(self.world, s) for s in self.world.slots}
                for d, q, obs in self.seen:
                    super().observe(d, q, obs)
            return super().prob(day, p, s, v)

        def observe(self, day, p, seen):
            self.seen.append((day, p, dict(seen)))
            if self.today == day:
                super().observe(day, p, seen)

    return Recent


def measure(cfg: dict, agents, seeds: int, early: int = 20) -> dict[str, tuple[float, float]]:
    """每种采办在 seeds 个世界里的（整局成单率，第二世起每世头 early 天的成单率）。"""
    g, out = cfg["game"], {}
    for make in agents:
        days, head = [], []
        for seed in range(g["seed"], g["seed"] + seeds):
            lives = play({**cfg, "game": {**g, "seed": seed}}, make)
            days += [x for log in lives for x in log]
            head += [x for log in lives[1:] for x in log[:early]]
        out[make.name] = (sum(days) / len(days), sum(head) / len(head) if head else float("nan"))
    return out


def main():
    ap = argparse.ArgumentParser(prog="stratabench.span", description=__doc__.splitlines()[0])
    ap.add_argument("--config")
    ap.add_argument("--seeds", type=int, default=10, help="对几个世界取平均")
    ap.add_argument("--days", type=int, nargs="+", default=[3, 10], help="只记最近几天，可以写多个")
    ap.add_argument("--early", type=int, default=20, help="重生后头几天单独统计")
    a = ap.parse_args()
    cfg = load(a.config)
    if configured(cfg):
        ap.error("规则基线还不会玩 Part A 的机制，请先把机制关掉。")
    g = cfg["game"]
    agents = [Anyone, *map(recent, a.days), ThisLife, Inference, Oracle]
    got = measure(cfg, agents, a.seeds, a.early)

    print(f"{a.seeds} 个世界的平均。{g['lives']} 世，每世 {g['life']} 天，死后空转 {g['gap']} 天；"
          f"人大约 {cfg['world']['tau']:g} 天一变。\n")
    print(f"{'':>8}{'整局':>8}{f'重生头 {a.early} 天':>12}")
    for make in agents:
        whole, head = got[make.name]
        print(f"{make.name if make is not Inference else '全记':>8}{whole:>10.1%}{head:>14.1%}")
    full, short, life = got[Inference.name], got[recent(a.days[-1]).name], got[ThisLife.name]
    print(f"\n记得比 {a.days[-1]} 天更久的价值：整局 {full[0] - short[0]:+.1%}")
    print(f"记得前世的价值：整局 {full[0] - life[0]:+.1%}，重生头 {a.early} 天 {full[1] - life[1]:+.1%}")


if __name__ == "__main__":
    main()
