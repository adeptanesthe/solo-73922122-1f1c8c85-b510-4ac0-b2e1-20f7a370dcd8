"""core.py 单元测试:可用 pytest 运行,也可直接 python3 tests/test_core.py。"""
import random
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import (MAX_SWAPS, ceil_div, plan_add_liquidity,
                  query_swap, same_out_run_length, simulate_batch_swap, swap_out)


def minted_at(x, budget, res_a, res_b, supply):
    """暴力枚举用的定义:换 x 个 A 后能铸的整数份额。"""
    dy = swap_out(x, res_a, res_b)
    ra, rb = res_a + x, res_b - dy
    return min((budget - x) * supply // ra, dy * supply // rb), dy


def brute_force_batch(res_a, res_b, amount_in, count, min_out=None):
    """逐笔暴力模拟,返回 (每笔兑出列表, 成交笔数, 停单笔号, 末态 ra, 末态 rb)。"""
    ra, rb = res_a, res_b
    outs = []
    filled = 0
    stopped_at = None
    for k in range(1, count + 1):
        o = swap_out(amount_in, ra, rb)
        if min_out and o < min_out:
            stopped_at = k
            outs.extend([None] * (count - k + 1))
            break
        outs.append(o)
        ra += amount_in
        rb -= o
        filled += 1
    return outs, filled, stopped_at, ra, rb


def expand_runs(batch):
    """把游程账展开成逐笔兑出列表(未成交位置为 None)。"""
    out = []
    for r in batch["runs"]:
        out.extend([r["out"]] * r["length"])
    out.extend([None] * (batch["count"] - batch["filled"]))
    return out


# ---------------- 原有加池逻辑测试 ----------------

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


# ---------------- 批量同额兑换:游程压缩 ----------------

def test_run_length_matches_bruteforce():
    """游程长度闭式公式与逐笔推进一致(随机参数)。"""
    rng = random.Random(101)
    for _ in range(500):
        ra = rng.randint(1, 10 ** 6)
        rb = rng.randint(1, 10 ** 6)
        a = rng.randint(1, 10 ** 4)
        remaining = rng.randint(1, 500)
        length = same_out_run_length(ra, rb, a, remaining)
        first = swap_out(a, ra, rb)
        # 逐笔核对:前 length 笔兑出相同,若 length < remaining 则下一笔必须变小
        for j in range(length):
            assert swap_out(a, ra + j * a, rb - j * first) == first
        if length < remaining:
            assert swap_out(a, ra + length * a, rb - length * first) < first


def test_batch_matches_bruteforce_random():
    """随机参数:游程账展开后与逐笔暴力完全一致(含储备/合计/段内累计)。"""
    rng = random.Random(202)
    for _ in range(500):
        ra0 = rng.randint(1, 10 ** 6)
        rb0 = rng.randint(1, 10 ** 6)
        a = rng.randint(1, 10 ** 4)
        n = rng.randint(1, 300)
        batch = simulate_batch_swap(ra0, rb0, a, n)
        outs, filled, stopped, ra, rb = brute_force_batch(ra0, rb0, a, n)
        assert expand_runs(batch) == outs
        assert batch["filled"] == filled and stopped is None
        assert batch["pool"] == {"res_a": ra, "res_b": rb}
        assert batch["total_in_a"] == filled * a
        assert batch["total_out_b"] == sum(outs)
        # 每段的边界、累计、段末储备
        cum = 0
        for r in batch["runs"]:
            assert r["end"] - r["start"] + 1 == r["length"]
            cum += r["out"] * r["length"]
            assert r["cum_out"] == cum
            assert r["res_a_after"] == ra0 + r["end"] * a
            assert r["res_b_after"] == rb0 - cum


def test_single_swap_backward_compatible():
    """count=1 与原单笔模拟规则完全一致。"""
    ra, rb, a = 1_000_000, 4_000_000, 200_000
    batch = simulate_batch_swap(ra, rb, a, 1)
    out = swap_out(a, ra, rb)
    assert batch["runs"] == [{
        "out": out, "length": 1, "start": 1, "end": 1,
        "cum_out": out,
        "res_a_after": ra + a, "res_b_after": rb - out,
    }]
    assert batch["filled"] == 1 and batch["stopped_at"] is None
    assert batch["pool"] == {"res_a": ra + a, "res_b": rb - out}


def test_long_same_value_segment_is_one_run():
    """长同值段:大池小单 10^6 笔兑出量恒定,只留 1 段(次线性留存)。"""
    ra0, rb0, a, n = 10 ** 9, 4 * 10 ** 9, 1, MAX_SWAPS
    t0 = time.time()
    batch = simulate_batch_swap(ra0, rb0, a, n)
    elapsed = time.time() - t0
    assert len(batch["runs"]) == 1
    r = batch["runs"][0]
    assert r["length"] == n and r["start"] == 1 and r["end"] == n
    # 与单笔公式一致
    assert r["out"] == swap_out(a, ra0, rb0)
    assert r["res_a_after"] == ra0 + n
    assert r["res_b_after"] == rb0 - r["out"] * n
    assert batch["total_out_b"] == r["out"] * n
    assert elapsed < 1.0  # 10^6 笔也应瞬时完成


def test_batch_runs_sublinear_on_million():
    """10^6 笔下多组配置:游程数远小于笔数(次线性),且前段与暴力一致。"""
    rng = random.Random(303)
    for _ in range(10):
        ra = rng.randint(1, 10 ** 9)
        rb = rng.randint(1, 10 ** 9)
        a = rng.randint(1, 10 ** 6)
        batch = simulate_batch_swap(ra, rb, a, MAX_SWAPS)
        assert len(batch["runs"]) <= MAX_SWAPS // 10  # 实测至多几个百分点
        # 前 200 笔与逐笔暴力对照
        bf, *_ = brute_force_batch(ra, rb, a, 200)
        assert expand_runs(batch)[:200] == bf


def test_min_out_stops_first_failing_swap():
    """最低到手 B:第一笔达不到门槛即停,停单笔与余单不扣 A、不动储备。"""
    ra0, rb0, a, n = 1_000_000, 4_000_000, 1_000, 200
    # 先无门槛跑一遍,找到第一个兑出 < 门槛的笔号
    full = simulate_batch_swap(ra0, rb0, a, n)
    # 门槛 = 首笔兑出 + 1 -> 第一笔就不达标,立即停
    threshold = full["runs"][0]["out"] + 1
    batch = simulate_batch_swap(ra0, rb0, a, n, threshold)
    assert batch["stopped_at"] == 1 and batch["filled"] == 0
    assert batch["runs"] == []
    assert batch["total_in_a"] == 0 and batch["total_out_b"] == 0
    assert batch["pool"] == {"res_a": ra0, "res_b": rb0}

    # 门槛 = 首笔兑出量:首笔达标,第二笔起变小 -> 停在第 2 笔
    batch2 = simulate_batch_swap(ra0, rb0, a, n, full["runs"][0]["out"])
    assert batch2["stopped_at"] == 2 and batch2["filled"] == 1

    # 门槛设在中途:与暴力逐笔停单一致,余单不扣 A
    mid_out = full["runs"][0]["out"] - 2
    stopped_batch = simulate_batch_swap(ra0, rb0, a, n, mid_out)
    outs, filled, stopped, ra, rb = brute_force_batch(ra0, rb0, a, n, mid_out)
    assert stopped_batch["stopped_at"] == stopped
    assert stopped_batch["filled"] == filled
    assert stopped_batch["pool"] == {"res_a": ra, "res_b": rb}
    assert expand_runs(stopped_batch) == outs
    # 停单笔恰好是第一个不达门槛的笔
    prev = query_swap(stopped_batch, stopped - 1)
    assert prev["filled"] and prev["out_b"] >= mid_out
    fail = query_swap(stopped_batch, stopped)
    assert fail["filled"] is False and fail["out_b"] is None
    # 余单同样未成交,储备停在最后成交笔后
    tail = query_swap(stopped_batch, n)
    assert tail["filled"] is False
    assert (tail["res_a_after"], tail["res_b_after"]) == (ra, rb)


def test_query_swap_by_seq():
    """按笔号查账:成交笔给兑出量与该笔入账后储备;二分定位与逐笔一致。"""
    ra0, rb0, a, n = 50_000, 200_000, 777, 500
    batch = simulate_batch_swap(ra0, rb0, a, n)
    outs, *_ = brute_force_batch(ra0, rb0, a, n)
    for seq in (1, 2, 17, 250, 499, 500):
        q = query_swap(batch, seq)
        assert q["filled"] and q["seq"] == seq and q["out_b"] == outs[seq - 1]
        cum_check = sum(outs[:seq])
        assert q["res_a_after"] == ra0 + seq * a
        assert q["res_b_after"] == rb0 - cum_check

    # 长游程段内的中间笔:储备必须是"该笔"入账后,而非段末
    ra1, rb1, a1, n1 = 10 ** 9, 4 * 10 ** 9, 1, MAX_SWAPS
    long_batch = simulate_batch_swap(ra1, rb1, a1, n1)
    assert len(long_batch["runs"]) == 1
    o = long_batch["runs"][0]["out"]
    for seq in (1, 2, 999_999, MAX_SWAPS):
        q = query_swap(long_batch, seq)
        assert q["filled"] and q["out_b"] == o
        assert q["res_a_after"] == ra1 + seq
        assert q["res_b_after"] == rb1 - o * seq
    # 越界笔号
    import pytest
    with pytest.raises(ValueError):
        query_swap(batch, 0)
    with pytest.raises(ValueError):
        query_swap(batch, n + 1)


def test_zero_out_tail_is_single_run():
    """小池把 B 换空后,后续兑出恒为 0:零输出尾段合并为 1 段。"""
    ra, rb, a, n = 10, 50, 10 ** 6, 10_000
    batch = simulate_batch_swap(ra, rb, a, n)
    outs, filled, _, fra, frb = brute_force_batch(ra, rb, a, n)
    assert expand_runs(batch) == outs
    # 最后一段是 0 输出,且覆盖所有零输出尾单
    assert batch["runs"][-1]["out"] == 0
    assert batch["runs"][-1]["length"] == n - filled + sum(1 for o in outs if o == 0)
    assert batch["pool"] == {"res_a": fra, "res_b": frb}
    # 零输出笔仍成交(扣 A、B 储备不变)
    q = query_swap(batch, n)
    assert q["filled"] and q["out_b"] == 0


def test_invalid_batch_arguments():
    import pytest
    with pytest.raises(ValueError):
        simulate_batch_swap(100, 100, 0, 10)
    with pytest.raises(ValueError):
        simulate_batch_swap(100, 100, 10, 0)
    assert same_out_run_length(100, 100, 10, 0) == 0


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
