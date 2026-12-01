"""恒定乘积 AMM 核心逻辑(纯整数运算,不依赖 Flask)。

规则(与需求对应):
- 兑出量:按扣除千分之三手续费后的精确输入量(in * 997/1000)计算,再向下取整;
  付出的 A 全额入池(储备 in 侧 += in,不按有效输入)。
- 加池:按换币后的储备比例,找出能铸最多整数 LP 份额的换币量 x;平手取更小的 x(少换 A)。
- 按铸成份额 m 计算两币应投入量 = ceil(m * reserve / supply),分别向上取整,余币退回。
"""

FEE_NUM = 997   # 扣除 0.3% 手续费后的有效输入分子
FEE_DEN = 1000

MAX_BUDGET = 10 ** 12  # 预算上限
MAX_SWAPS = 10 ** 6    # 一次批量模拟兑换的最大笔数


def swap_out(amount_in: int, reserve_in: int, reserve_out: int) -> int:
    """A 换 B 的兑出量:有效输入 = amount_in * 997/1000,结果向下取整。

    out = floor( amount_in*997 * reserve_out / (reserve_in*1000 + amount_in*997) )
    付出的 amount_in 全额计入输入侧储备(调用方负责)。
    """
    if amount_in <= 0:
        return 0
    eff = amount_in * FEE_NUM
    return (eff * reserve_out) // (reserve_in * FEE_DEN + eff)


def ceil_div(a: int, b: int) -> int:
    """a/b 向上取整(a >= 0, b > 0)。"""
    return -(-a // b)


class AddPlan:
    """一次"先换后加"的完整方案(全部整数,最小单位)。"""

    def __init__(self, swap_in_a, swap_out_b, minted, dep_a, dep_b,
                 refund_a, refund_b, res_a_after, res_b_after, supply_after):
        self.swap_in_a = swap_in_a        # 内部兑换付出的 A
        self.swap_out_b = swap_out_b      # 内部兑换得到的 B
        self.minted = minted              # 新铸 LP 份额
        self.dep_a = dep_a                # 实际投入池子的 A
        self.dep_b = dep_b                # 实际投入池子的 B
        self.refund_a = refund_a          # 退回钱包的 A
        self.refund_b = refund_b          # 退回钱包的 B
        self.res_a_after = res_a_after    # 完成后 A 储备
        self.res_b_after = res_b_after    # 完成后 B 储备
        self.supply_after = supply_after  # 完成后 LP 总份额

    def as_dict(self):
        return {k: getattr(self, k) for k in (
            "swap_in_a", "swap_out_b", "minted", "dep_a", "dep_b",
            "refund_a", "refund_b", "res_a_after", "res_b_after", "supply_after")}


def _terms(x, budget, res_a, res_b, supply):
    """换 x 个 A 后:两侧各自能铸的份额 (a_term, b_term) 及兑出量 dy。

    a_term = floor((budget - x) * S / (Ra + x))   —— 随 x 单调不增
    b_term = floor(dy * S / (Rb - dy))            —— 随 x 单调不减
    """
    dy = swap_out(x, res_a, res_b)
    ra = res_a + x
    rb = res_b - dy
    a_term = (budget - x) * supply // ra
    b_term = dy * supply // rb
    return a_term, b_term, dy


def plan_add_liquidity(res_a: int, res_b: int, supply: int, budget: int) -> AddPlan:
    """在储备 (res_a, res_b)、总份额 supply 下,用 budget 个 A 规划最优加池方案。

    minted(x) = min(a_term(x), b_term(x)) 是单峰函数(不增与不减的较小者),
    先二分找交点 x* = max{ x : b_term(x) <= a_term(x) },最大值只可能出现在
    x* 或 x*+1;平手时在左侧平台内再二分取最小的 x(少换 A)。
    """
    lo, hi = 0, budget
    while lo < hi:
        mid = (lo + hi + 1) // 2
        a_t, b_t, _ = _terms(mid, budget, res_a, res_b, supply)
        if b_t <= a_t:
            lo = mid
        else:
            hi = mid - 1
    x_star = lo
    _, b_t, dy_star = _terms(x_star, budget, res_a, res_b, supply)
    m_left = b_t  # x* 处 b_term <= a_term,故 minted = b_term

    best_x, best_m, best_dy = x_star, m_left, dy_star
    if x_star + 1 <= budget:
        a_t1, b_t1, dy1 = _terms(x_star + 1, budget, res_a, res_b, supply)
        m_right = a_t1  # x*+1 处 b_term > a_term,故 minted = a_term
        if m_right > m_left:
            best_x, best_m, best_dy = x_star + 1, m_right, dy1
        # m_right == m_left 为平手 -> 保留更小的 x(左侧)

    if best_x == x_star:
        # 左侧 [0, x*] 上 minted = b_term 单调不减,找第一个达到 m_left 的 x
        lo2, hi2 = 0, x_star
        while lo2 < hi2:
            mid = (lo2 + hi2) // 2
            _, b_t, _ = _terms(mid, budget, res_a, res_b, supply)
            if b_t >= m_left:
                hi2 = mid
            else:
                lo2 = mid + 1
        best_x = lo2
        _, _, best_dy = _terms(best_x, budget, res_a, res_b, supply)
        best_m = m_left

    ra = res_a + best_x          # 换币后储备(付出的 A 全额入池)
    rb = res_b - best_dy
    dep_a = ceil_div(best_m * ra, supply)   # 按铸成份额算应投入量,向上取整
    dep_b = ceil_div(best_m * rb, supply)
    return AddPlan(
        swap_in_a=best_x,
        swap_out_b=best_dy,
        minted=best_m,
        dep_a=dep_a,
        dep_b=dep_b,
        refund_a=budget - best_x - dep_a,   # 余币退回
        refund_b=best_dy - dep_b,
        res_a_after=ra + dep_a,
        res_b_after=rb + dep_b,
        supply_after=supply + best_m,
    )


# ===================== 批量同额 A 换 B(游程压缩) =====================
#
# 同额连续兑换的背景:每笔都付固定 a 个 A,第 j 笔(从 0 起)入池前储备为
#     R_a(j) = R_a0 + j*a
#     R_b(j) = R_b0 - 前 j 笔兑出 B 之和
# 兑出量 o_j = floor(eff * R_b(j) / (1000*R_a(j) + eff)),eff = 997*a。
# 由于 (R_b / R_a) 随笔数单调不增,o_j 也是单调不增的非负整数序列;
# 连续相同的 o_j 压成一个"游程"。游程数对段长 n 次线性(实测 n=10^6 时
# 至多数万段,长同值段只有 1 段),因此入账计算量与账目留存量都随段长
# 次线性增长;按笔号查账用二分,为 O(log 游程数)。


def same_out_run_length(res_a: int, res_b: int, amount_in: int, remaining: int) -> int:
    """从当前储备起,后续兑出量与第一笔相同的连续笔数(1 <= 返回 <= remaining)。

    第一笔兑出 o = floor(eff*R_b / D),D = 1000*R_a + eff,eff = 997*amount_in。
    再走 j 笔(j >= 0,共 j+1 笔)后仍兑出 o 的充要条件:
        eff*(R_b - j*o) >= o*(1000*(R_a + j*a) + eff)
    化简得 j <= (eff*R_b - o*D) / (o*(1000*a + eff));o = 0 时恒成立,
    整段剩余笔数兑出都是 0。全程整数运算、O(1)。
    """
    if remaining <= 0:
        return 0
    eff = amount_in * FEE_NUM
    denom = FEE_DEN * res_a + eff
    out = (eff * res_b) // denom
    if out == 0:
        return remaining
    j_max = (eff * res_b - out * denom) // (out * (FEE_DEN * amount_in + eff))
    return min(remaining, j_max + 1)


def simulate_batch_swap(res_a: int, res_b: int, amount_in: int,
                        count: int, min_out: int = None) -> dict:
    """同额 A 换 B 批量模拟(count 笔,每笔付 amount_in 个 A)。

    - 每笔沿用 swap_out 的手续费/向下取整规则,付出的 A 全额入池、B 出池;
    - min_out 为 None 或 <= 0 表示不设门槛;否则遇到第一笔兑出 < min_out
      即停,该笔及其后余单均不成交、不扣 A;
    - 以游程(连续相同兑出量)压缩留存账目,游程数对 count 次线性。

    返回:
      输入快照 in_pool / in_a / count / min_out;
      filled: 实际成交笔数;stopped_at: 停单笔号(1 起,未停为 None);
      total_in_a / total_out_b: 成交单合计;
      pool: 全部成交后的池储备;
      runs: [{"out","length","start","end","cum_out","res_a_after","res_b_after"}],
            start/end 为 1 起闭区间笔号,cum_out 为截至该段末尾累计兑出 B,
            res_*_after 为该段最后一笔入账后的两币储备。
    """
    if amount_in <= 0 or count <= 0:
        raise ValueError("兑换额与笔数必须为正整数")
    ra, rb = res_a, res_b
    remaining = count
    eff = amount_in * FEE_NUM
    runs = []
    filled = 0
    total_out = 0
    stopped_at = None

    while remaining > 0:
        denom = FEE_DEN * ra + eff
        out = (eff * rb) // denom
        if min_out and out < min_out:
            stopped_at = filled + 1   # 该笔不成交,余单不扣 A
            break
        length = same_out_run_length(ra, rb, amount_in, remaining)
        seg_out = out * length
        ra += length * amount_in
        rb -= seg_out
        filled += length
        total_out += seg_out
        runs.append({
            "out": out,
            "length": length,
            "start": filled - length + 1,
            "end": filled,
            "cum_out": total_out,
            "res_a_after": ra,
            "res_b_after": rb,
        })
        remaining -= length

    return {
        "in_pool": {"res_a": res_a, "res_b": res_b},
        "in_a": amount_in,
        "count": count,
        "min_out": min_out if (min_out and min_out > 0) else None,
        "filled": filled,
        "stopped_at": stopped_at,
        "total_in_a": filled * amount_in,
        "total_out_b": total_out,
        "pool": {"res_a": ra, "res_b": rb},
        "runs": runs,
    }


def query_swap(batch: dict, seq: int) -> dict:
    """按笔号(1 起)查最近一批中的某笔:兑出 B 与该笔入账后的两币储备。

    游程上二分定位,O(log 游程数);段内储备由段末状态按笔号反推,
    不展开整段(单段也可覆盖上百万笔)。seq 超出成交范围(含停单笔及其后余单)
    返回 filled=False(未成交),储备取最后一笔成交后的状态。
    """
    if seq <= 0 or seq > batch["count"]:
        raise ValueError("笔号必须在 1..%d 之间" % batch["count"])
    runs = batch["runs"]
    if seq > batch["filled"]:
        return {
            "seq": seq,
            "filled": False,
            "out_b": None,
            "res_a_after": batch["pool"]["res_a"],
            "res_b_after": batch["pool"]["res_b"],
        }
    lo, hi = 0, len(runs) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if runs[mid]["end"] >= seq:
            hi = mid
        else:
            lo = mid + 1
    run = runs[lo]
    # 段内第 seq 笔入账后 = 段末状态回退(段长 - 段内已成交笔数)笔
    done_in_run = seq - run["start"] + 1
    back = run["length"] - done_in_run
    return {
        "seq": seq,
        "filled": True,
        "out_b": run["out"],
        "res_a_after": run["res_a_after"] - back * batch["in_a"],
        "res_b_after": run["res_b_after"] + back * run["out"],
    }
