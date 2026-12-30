import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "gitops/gpu-hub/app"
sys.path.insert(0, str(APP))

import scheduler  # noqa: E402
from scheduler import Job, Machine, Person, Usage  # noqa: E402

PEOPLE = [Person("rupan", 2), Person("sam"), Person("alex")]
SMALL = Machine("small", "rupan", 4, 8)
BIG = Machine("big", "sam", 12, 12)


def plan(jobs, machines=(SMALL, BIG), balance=None):
    return scheduler.plan(PEOPLE, machines, jobs, balance or {})


class SchedulerTests(unittest.TestCase):
    def test_prefer_stable_capacity(self) -> None:
        laptop = Machine("mobile", "rupan", 4, 8, profile="laptop")
        server = Machine("lab", "rupan", 4, 8, profile="server")
        jobs = [Job("a", "alex", "normal", 1)]
        for machines, expected in [
            ([laptop, SMALL, server], "lab"),
            ([laptop, SMALL], "small"),
            ([laptop], "mobile"),
        ]:
            self.assertEqual(plan(jobs, machines).start, [("a", expected, 1)])

    def test_smallest_card_that_fits(self) -> None:
        self.assertEqual(
            plan([Job("a", "alex", "normal", 1)]).start, [("a", "small", 1)]
        )
        self.assertEqual(
            plan([Job("a", "alex", "normal", 1, gpu_gib=8)]).start, [("a", "big", 1)]
        )
        self.assertEqual(plan([Job("a", "alex", "normal", 1, gpu_gib=24)]).start, [])

    def test_higher_priority_interrupts_the_lowest_and_equals_wait(self) -> None:
        running = [
            Job("n", "rupan", "normal", 1, machine="big", started=1),
            Job("l", "sam", "low", 2, machine="small", started=2),
        ]
        self.assertEqual(plan([*running, Job("x", "alex", "normal", 3)]).stop, ["l"])
        self.assertEqual(plan([*running, Job("x", "alex", "low", 3)]).stop, [])

    def test_a_stopping_job_is_not_joined_by_a_second_victim(self) -> None:
        jobs = [
            Job("l1", "sam", "low", 1, machine="small", started=1, stopping=True),
            Job("l2", "rupan", "low", 1, machine="big", started=1),
            Job("x", "alex", "high", 3),
        ]
        self.assertEqual(plan(jobs), scheduler.Plan([], []))

    def test_owner_comes_first_on_their_own_machine(self) -> None:
        jobs = [
            Job("x", "alex", "high", 1, gpu_gib=8, machine="big", started=1),
            Job("s", "sam", "low", 2, gpu_gib=8),
        ]
        self.assertEqual(plan(jobs).stop, ["x"])

    def test_jobs_beyond_the_guarantee_give_way(self) -> None:
        machines = [Machine(f"m{i}", "rupan", 4, 8) for i in range(3)]
        greedy = [Job(f"a{i}", "alex", "high", i) for i in range(4)]
        self.assertEqual(len(plan(greedy, machines).start), 3)
        running = [
            Job(f"a{i}", "alex", "high", i, machine=f"m{i}", started=i)
            for i in range(3)
        ]
        result = plan([*running, Job("s", "sam", "normal", 9)], machines)
        self.assertEqual(result.stop, ["a2"])

    def test_the_lighter_user_goes_first(self) -> None:
        jobs = [Job("a", "alex", "normal", 1), Job("s", "sam", "normal", 2)]
        result = plan(jobs, [SMALL], {"alex": 5.0, "sam": 1.0})
        self.assertEqual(result.start, [("s", "small", 1)])

    def test_balance_counts_lending_weight_and_age(self) -> None:
        week = scheduler.HALF_LIFE_SECONDS
        usage = [
            Usage("alex", "sam", 8, week),
            Usage("rupan", "sam", 8, week),
            Usage("sam", "sam", 100, week),
        ]
        self.assertEqual(
            scheduler.balances(PEOPLE, usage, week),
            {"alex": 8.0, "rupan": 4.0, "sam": -16.0},
        )
        faded = scheduler.balances(PEOPLE, usage, 2 * week)
        self.assertAlmostEqual(faded["alex"], 4.0)

    def test_owner_controls_who_uses_a_machine(self) -> None:
        picky = Machine("big", "sam", 12, 12, accepts=frozenset({"rupan"}))
        self.assertEqual(plan([Job("a", "alex", "high", 1)], [picky]).start, [])
        self.assertEqual(len(plan([Job("a", "sam", "low", 1)], [picky]).start), 1)
        paused = Machine("big", "sam", 12, 12, paused=True)
        self.assertEqual(plan([Job("a", "sam", "high", 1)], [paused]).start, [])

    def test_outside_work_is_only_displaced_by_a_higher_rank(self) -> None:
        busy = Machine("small", "rupan", 4, 8, outside_rank=1)
        self.assertEqual(plan([Job("a", "alex", "normal", 1)], [busy]).start, [])
        self.assertEqual(plan([Job("a", "rupan", "normal", 1)], [busy]).start, [])
        self.assertEqual(len(plan([Job("a", "alex", "high", 1)], [busy]).start), 1)


if __name__ == "__main__":
    unittest.main()
