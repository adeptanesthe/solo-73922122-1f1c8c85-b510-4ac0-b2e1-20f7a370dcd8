"""core.py 单元测试:可用 pytest 运行,也可直接 python3 tests/test_core.py。"""
import random
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import ceil_div, plan_add_liquidity, swap_out


def minted_at(x, budget, res_a, res_b, supply):
    """暴力枚举用的定义:换 x 个 A 后能铸的整数份额。"""
    dy = swap_out(x, res_a, res_b)
    ra, rb = res_a + x, res_b - dy
    return min((budget - x) * supply // ra, dy * supply // rb), dy


def test_swap_out_formula_and_floor():
    # out = floor(in*997*Rb / (Ra*1000 + in*997))
    assert swap_out(1000, 1_000_000, 4_000_000) == (1000 * 997 * 4_000_000) // (1_000_000 * 1000 + 1000 * 997)
    # 向下取整:构造不能整除的情形
    assert swap_out(1, 3, 7) == (997 * 7) // (3000 + 997) == 1
    assert swap_out(0, 3, 7) == 0
    # 兑出量恒小于输出侧储备
    assert swap_out(10 ** 12, 1000, 1000) < 1000


def test_ceil_div():
    assert ceil_div(0, 5) == 0
    assert ceil_div(10, 5) == 2
    assert ceil_div(11, 5) == 3
    assert ceil_div(1, 1) == 1


def test_optimizer_matches_bruteforce():
    """随机小参数下,与暴力枚举比较:份额最大,且平手取最小换币量。"""
    rng = random.Random(20261130)
    for i in range(400):
        res_a = rng.randint(1, 500)
        res_b = rng.randint(1, 500)
        supply = rng.randint(1, 200)
        budget = rng.randint(1, 300)
        plan = plan_add_liquidity(res_a, res_b, supply, budget)

        ms = [minted_at(x, budget, res_a, res_b, supply)[0] for x in range(budget + 1)]
        best_m = max(ms)
        best_x = ms.index(best_m)  # 平手取最小 x
        assert plan.minted == best_m, (i, res_a, res_b, supply, budget)
        assert plan.swap_in_a == best_x, (i, res_a, res_b, supply, budget)


def test_accounting_invariants():
    """投入量向上取整、余币非负、账平。"""
    rng = random.Random(7)
    for _ in range(300):
        res_a = rng.randint(1, 10 ** 6)
        res_b = rng.randint(1, 10 ** 6)
        supply = rng.randint(1, 10 ** 6)
        budget = rng.randint(1, 10 ** 6)
        p = plan_add_liquidity(res_a, res_b, supply, budget)
        ra, rb = res_a + p.swap_in_a, res_b - p.swap_out_b
        # 账平:预算 = 换币 + 投入 + 退回;换来的 B = 投入 + 退回
        assert p.swap_in_a + p.dep_a + p.refund_a == budget
        assert p.dep_b + p.refund_b == p.swap_out_b
        assert p.refund_a >= 0 and p.refund_b >= 0
        # 投入量 = ceil(m * 储备 / 总份额)
        assert p.dep_a == ceil_div(p.minted * ra, supply)
        assert p.dep_b == ceil_div(p.minted * rb, supply)
        # 完成后状态
        assert p.res_a_after == ra + p.dep_a
        assert p.res_b_after == rb + p.dep_b
        assert p.supply_after == supply + p.minted


def test_big_budget_fast_and_valid():
    p = plan_add_liquidity(1_000_000, 4_000_000, 2_000_000, 10 ** 12)
    assert p.minted > 0
    assert p.swap_in_a + p.dep_a + p.refund_a == 10 ** 12


def test_known_sample():
    p = plan_add_liquidity(1_000_000, 4_000_000, 2_000_000, 100_000)
    assert p.swap_in_a == 48882
    assert p.swap_out_b == 185882
    assert p.minted == 97470
    assert p.res_a_after == 1_100_000 and p.res_b_after == 4_000_000


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
