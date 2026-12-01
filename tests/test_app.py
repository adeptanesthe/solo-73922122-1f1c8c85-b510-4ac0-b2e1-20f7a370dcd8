"""app.py 端到端测试(Flask test client):可直接 python3 tests/test_app.py 运行。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web

SAMPLE = {"res_a": "1000000", "res_b": "4000000", "supply": "2000000",
          "budget": "100000", "min_lp": "80000"}


def fresh_client():
    for k in ("pool", "wallet", "quote", "sim", "actual", "error"):
        web.STATE[k] = None
    return web.app.test_client()


def test_index_prefilled():
    c = fresh_client()
    r = c.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for v in SAMPLE.values():
        assert f'value="{v}"' in html


def test_quote_then_reserve_change_then_confirm():
    """试算 -> 他人兑换使储备变化 -> 确认加池按当时储备重算。"""
    c = fresh_client()
    r = c.post("/quote", data=SAMPLE)
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "48,882" in html and "185,882" in html and "97,470" in html  # 试算结果
    assert web.STATE["pool"] == {"res_a": 1_000_000, "res_b": 4_000_000, "supply": 2_000_000}

    r = c.post("/simulate", data={"sim_in": "200000"})
    assert r.status_code == 200
    assert web.STATE["pool"]["res_a"] == 1_200_000
    assert web.STATE["pool"]["res_b"] == 4_000_000 - 664_999

    r = c.post("/confirm")
    html = r.get_data(as_text=True)
    assert "实办成功" in html
    # 按变化后储备重算的方案,而非试算方案
    assert "49,073" in html and "130,646" in html and "81,542" in html
    assert web.STATE["pool"] == {"res_a": 1_299_999, "res_b": 3_335_000, "supply": 2_081_542}


def test_confirm_below_min_lp_refunds_all():
    """达不到最低份额:整笔退回,池储备和总份额照旧。"""
    c = fresh_client()
    data = dict(SAMPLE, min_lp="99999999")
    c.post("/quote", data=data)
    before = dict(web.STATE["pool"])
    r = c.post("/confirm")
    html = r.get_data(as_text=True)
    assert "实办失败" in html and "整笔退回" in html
    assert web.STATE["pool"] == before  # 池子未变


def test_validation():
    c = fresh_client()
    assert c.post("/quote", data=dict(SAMPLE, res_a="0")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget="abc")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget=str(10 ** 12 + 1))).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, min_lp="-5")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget=str(10 ** 12))).status_code == 200
    # 未试算就模拟/确认
    c = fresh_client()
    assert c.post("/simulate", data={"sim_in": "1"}).status_code == 400
    assert c.post("/confirm").status_code == 400


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
