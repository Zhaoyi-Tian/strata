"""指称发布时的本性资格，与历史可解析性、路途变化和当次失手分别验证。"""

import unittest
from unittest.mock import patch

from strata import Env, load
from strata.config import ROOT
from strata.mechanisms.reference_orders import ReferenceOrders


def scenario(name="more-memory", *, max_hops=2, noise=0):
    cfg = load(ROOT / "config" / f"{name}.toml")
    cfg["world"].update(tau=10**12, shock=[0, 0])
    cfg["game"].update(lives=1, life=10, noise=noise)
    reference = ReferenceOrders(rate=1, max_hops=max_hops)
    env = Env(cfg, mechanisms=[reference])
    want = {s: values[0] for s, values in env.world.slots.items()}
    for person in env.world.people:
        for slot, value in want.items():
            env.world.own[slot][person] = value
    env.game.order_at = lambda day: dict(want)
    env.reset()
    return env, reference


def buy(env, person):
    return env.step(f"找 {env.name(person)}")


class TestReferenceEligibility(unittest.TestCase):
    def test_each_hidden_requirement_filters_both_histories(self):
        for name in ("default", "more-memory", "abstract", "houses"):
            slots = load(ROOT / "config" / f"{name}.toml")["view"]["slots"]
            for slot in (s for s in slots if not s["visible"]):
                for hops in (1, 2):
                    with self.subTest(config=name, slot=slot["name"], max_hops=hops):
                        env, reference = scenario(name, max_hops=hops)
                        person = next(iter(env.ask.stalls))
                        buy(env, person)
                        self.assertEqual(env.game.order.target, person)
                        self.assertEqual(len(reference.orders), 1)
                        # 一笔公开交易和一张公开指称都已经指向此人；其本性随后变化。
                        env.world.own[slot["name"]][person] = slot["values"][1]
                        env.step("不做")
                        self.assertIsNone(env.game.order.target)
                        self.assertIsNone(env.ask.reference)
                        self.assertEqual(len(reference.orders), 1)
                        self.assertEqual(env.ask.want[slot["name"]], slot["values"][0])
                        # 其他合格人物没有对应历史，不能为了发指称而凭空引用他们。
                        self.assertTrue(any(p != person and all(env.world.value(p, s) == v
                                                              for s, v in env.ask.want.items())
                                            for p in env.world.people))

    def test_qualified_history_remains_selectable(self):
        env, _ = scenario(max_hops=1)
        first, second = list(env.ask.stalls)[:2]
        buy(env, first)
        buy(env, second)  # 认错指称人物仍是一笔已公开的交易，可以被后续订单引用。
        self.assertEqual([t["person"] for t in env.game.trades], [first, second])
        slot = env.game.hidden[-1]
        env.world.own[slot][first] = env.world.slots[slot][1]
        env.step("不做")
        self.assertEqual(env.game.order.target, second)
        self.assertEqual(env.ask.reference["kind"], "transaction")
        self.assertEqual(env.ask.reference["day"], 2)

    def test_qualified_one_and_two_hops_complete_across_worldviews(self):
        for name in ("default", "more-memory", "abstract", "houses"):
            with self.subTest(config=name):
                env, reference = scenario(name)
                person = next(iter(env.ask.stalls))
                with patch.object(reference, "rng") as rng:
                    rng.return_value.random.return_value = 0
                    rng.return_value.choice.side_effect = lambda candidates: candidates[-1]
                    buy(env, person)
                    self.assertEqual(env.game.order.hops, 1)
                    env.step("不做")
                    self.assertEqual(env.game.order.hops, 2)
                    self.assertEqual(env.game.order.target, person)
                    self.assertEqual(env.ask.reference, {"kind": "order", "day": 2})
                    self.assertNotIn("target", env.ask.reference)
                    _, _, info = buy(env, person)
                settlement = next(e for e in info["mechanism_events"] if e["kind"] == "settlement")
                self.assertEqual(settlement["outcome"], "done")
                self.assertFalse(settlement["wrong_person"])

    def test_ordinary_fallback_does_not_promise_a_solvable_world(self):
        env, _ = scenario()
        buy(env, next(iter(env.ask.stalls)))
        slot = env.game.hidden[-1]
        for person in env.world.people:
            env.world.own[slot][person] = env.world.slots[slot][1]
        env.step("不做")
        self.assertIsNone(env.ask.reference)
        self.assertIsNone(env.game.order.target)
        self.assertFalse(any(all(env.world.value(p, s) == v for s, v in env.ask.want.items())
                             for p in env.world.people))

    def test_post_issue_change_can_still_fail_at_settlement(self):
        env, _ = scenario()
        person = next(iter(env.ask.stalls))
        buy(env, person)
        order_id = env.game.order.id
        self.assertEqual(env.game.order.target, person)
        slot = env.game.hidden[-1]
        env.world.own[slot][person] = env.world.slots[slot][1]
        _, _, info = buy(env, person)
        settlement = next(e for e in info["mechanism_events"] if e["kind"] == "settlement")
        self.assertEqual(settlement["order_id"], order_id)
        self.assertEqual(settlement["outcome"], "fail")
        self.assertFalse(settlement["wrong_person"])

    def test_cross_region_travel_can_outlive_eligibility(self):
        env, _ = scenario()
        person, home = next(iter(env.ask.stalls)), env.game.here
        buy(env, person)
        distant = next(v for v in env.world.villages if env.world.distance(home, v))
        env.step(f"去 {env.name(distant)}")
        env.step("不做")
        order_id, issued_day = env.game.order.id, env.world.day
        self.assertEqual(env.game.order.target, person)
        self.assertTrue(all(env.world.value(person, s) == v for s, v in env.ask.want.items()))
        step, slot = env.world.step, env.game.hidden[-1]

        def change_on_the_road():
            step()
            env.world.own[slot][person] = env.world.slots[slot][1]

        with patch.object(env.world, "step", side_effect=change_on_the_road):
            env.step(f"去 {env.name(home)}")
        self.assertEqual(env.world.day, issued_day + 1)
        self.assertEqual(env.game.order.id, order_id)
        _, _, info = buy(env, person)
        settlement = next(e for e in info["mechanism_events"] if e["kind"] == "settlement")
        self.assertEqual(settlement["order_id"], order_id)
        self.assertEqual(settlement["outcome"], "fail")
        self.assertFalse(settlement["wrong_person"])

    def test_eligibility_uses_nature_not_noisy_performance(self):
        for qualified in (False, True):
            with self.subTest(qualified=qualified):
                env, _ = scenario(noise=1)
                person = next(iter(env.ask.stalls))
                if not qualified:
                    for slot in env.game.hidden:
                        env.world.own[slot][person] = env.world.slots[slot][1]
                buy(env, person)
                self.assertEqual(env.game.log, [not qualified])
                self.assertEqual(env.game.order.target, person if qualified else None)
                if qualified:
                    _, _, info = buy(env, person)
                    settlement = next(e for e in info["mechanism_events"] if e["kind"] == "settlement")
                    self.assertEqual(settlement["outcome"], "fail")
                    self.assertFalse(settlement["wrong_person"])
                    self.assertTrue(all(settlement["actual"][s] != settlement["shown"][s]
                                        for s in env.game.hidden))


if __name__ == "__main__":
    unittest.main()
