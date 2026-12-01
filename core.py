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
