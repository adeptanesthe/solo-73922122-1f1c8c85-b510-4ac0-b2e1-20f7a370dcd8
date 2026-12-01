"""完工自测:长同值段与中途停单的办理/查账,以及次线性计时。

直接运行:python3 tests/selfcheck_batch.py
不依赖 pytest;逐笔暴力仅用于小批量对照,大批量只靠游程闭式解。
"""
import sys
import os
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import MAX_SWAPS, query_swap, simulate_batch_swap, swap_out


def brute(ra, rb, a, n, min_out=None):
    """逐笔暴力,返回 (outs, filled, stopped_at, ra, rb)。"""
    outs, filled, stopped = [], 0, None
    for k in range(1, n + 1):
        o = swap_out(a, ra, rb)
        if min_out and o < min_out:
            stopped = k
            outs += [None] * (n - k + 1)
            break
        outs.append(o)
        ra += a
        rb -= o
        filled += 1
    return outs, filled, stopped, ra, rb


def expand(batch):
    out = []
    for r in batch["runs"]:
        out += [r["out"]] * r["length"]
    out += [None] * (batch["count"] - batch["filled"])
    return out


def check_long_same_value_segment():
    """10^6 笔同额小单在大池下兑出量恒定:1 段入账、瞬时完成、逐笔可查。"""
    ra0, rb0, a, n = 10 ** 9, 4 * 10 ** 9, 1, MAX_SWAPS
    t0 = time.time()
    batch = simulate_batch_swap(ra0, rb0, a, n)
    dt = time.time() - t0
    assert len(batch["runs"]) == 1, "长同值段应只留存 1 段"
    r = batch["runs"][0]
    assert r["length"] == n and r["out"] == swap_out(a, ra0, rb0) == 3
    assert batch["total_in_a"] == n and batch["total_out_b"] == 3 * n
    assert batch["pool"] == {"res_a": ra0 + n, "res_b": rb0 - 3 * n}
    assert dt < 1.0, f"10^6 笔办理耗时 {dt:.3f}s 超过 1s"
    for seq in (1, 123456, n):
        q = query_swap(batch, seq)
        assert q["filled"] and q["out_b"] == 3
        assert q["res_a_after"] == ra0 + seq * a
        assert q["res_b_after"] == rb0 - 3 * seq
    print(f"[长同值段] 10^6 笔 -> 1 段,耗时 {dt*1000:.2f}ms,合计兑出 {batch['total_out_b']:,} B,"
          f"末态储备 {batch['pool']['res_a']:,}/{batch['pool']['res_b']:,};抽查笔号 1/123456/10^6 查账一致")


def check_midway_stop_and_query():
    """中途停单:停单笔与余单不扣 A;查账从停单笔起均为未成交;前段与暴力一致。"""
    ra0, rb0, a, n = 1_000_000, 4_000_000, 10_000, 50
    full = simulate_batch_swap(ra0, rb0, a, n)
    threshold = full["runs"][0]["out"]  # 第二笔兑出变小 -> 停在第 2 笔

    batch = simulate_batch_swap(ra0, rb0, a, n, threshold)
    outs_bf, filled_bf, stop_bf, ra_bf, rb_bf = brute(ra0, rb0, a, n, threshold)
    assert batch["stopped_at"] == stop_bf == 2
    assert batch["filled"] == filled_bf == 1
    assert expand(batch) == outs_bf
    assert batch["total_in_a"] == a and batch["pool"] == {"res_a": ra_bf, "res_b": rb_bf}

    q1 = query_swap(batch, 1)
    assert q1["filled"] and q1["out_b"] == threshold
    for seq in (2, 25, 50):
        q = query_swap(batch, seq)
        assert not q["filled"] and q["out_b"] is None
        assert (q["res_a_after"], q["res_b_after"]) == (ra_bf, rb_bf)
    print(f"[中途停单] 门槛 {threshold} B:第 2 笔停单,仅扣 10,000 A,"
          f"储备停在 {ra_bf:,}/{rb_bf:,};笔号 2/25/50 查账均为未成交,笔号 1 成交得 {q1['out_b']:,} B")

    # 第一笔即不达标:整批不动
    batch0 = simulate_batch_swap(ra0, rb0, a, n, threshold + 1)
    assert batch0["stopped_at"] == 1 and batch0["filled"] == 0
    assert batch0["runs"] == [] and batch0["pool"] == {"res_a": ra0, "res_b": rb0}
    assert not query_swap(batch0, 1)["filled"]
    print(f"[首笔即停] 门槛 {threshold + 1} B:0 笔成交,池储备原样 {ra0:,}/{rb0:,}")


def check_sublinearity():
    """次线性:办理耗时/游程留存随段长次线性;并与小批量逐笔暴力对照。"""
    ra0, rb0, a = 10 ** 9, 4 * 10 ** 9, 1
    sizes = [1_000, 10_000, 100_000, MAX_SWAPS]
    prev_t = None
    for n in sizes:
        t0 = time.time()
        batch = simulate_batch_swap(ra0, rb0, a, n)
        dt = time.time() - t0
        print(f"[次线性] n={n:>7,} 游程段数={len(batch['runs']):>4} 耗时={dt * 1000:7.2f}ms")
        assert len(batch["runs"]) <= max(1, n // 100)
        if prev_t is not None:
            assert dt < prev_t * 50  # 笔数 x10,耗时远小于 x10
        prev_t = dt
    # 小批量暴力对照(含变化输出的参数组合)
    ra, rb, aa, nn = 50_000, 200_000, 777, 400
    batch = simulate_batch_swap(ra, rb, aa, nn)
    outs_bf, *_ = brute(ra, rb, aa, nn)
    assert expand(batch) == outs_bf
    print(f"[暴力对照] 400 笔变化输出:游程 {len(batch['runs'])} 段,展开后与逐笔暴力完全一致")


def check_runs_hold_per_swap_reserves():
    """每段段末储备 = 该段最后一笔入账后的储备,且全程账平。"""
    ra0, rb0, a, n = 2_000_000, 9_000_000, 333, 10_000
    batch = simulate_batch_swap(ra0, rb0, a, n)
    cum = 0
    for r in batch["runs"]:
        cum += r["out"] * r["length"]
        assert r["cum_out"] == cum
        assert r["res_a_after"] == ra0 + r["end"] * a
        assert r["res_b_after"] == rb0 - cum
    assert batch["total_out_b"] == cum
    print(f"[账目守恒] 10,000 笔压成 {len(batch['runs'])} 段,各段累计兑出与段末储备逐段账平")


if __name__ == "__main__":
    check_long_same_value_segment()
    check_midway_stop_and_query()
    check_sublinearity()
    check_runs_hold_per_swap_reserves()
    print("全部自测通过")
