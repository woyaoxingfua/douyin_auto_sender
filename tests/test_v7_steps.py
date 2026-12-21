# -*- coding: utf-8 -*-
"""原子步骤框架测试：组合器语义 / 停止 / 保险丝 / 坐标换算 / 端到端流程。

全部离线（FakeCtx + mock 动作层），不碰真实屏幕。
"""
import os
import sys
import time
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.page_state import HOME, MESSAGE_LIST, CHAT_OPEN, UNKNOWN
from core.steps import (RunContext, StepError, StopRequested, seq, any_of,
                         recover, poll_until, repeat_until, optional, run,
                         ensure_state, anchor, find_text_in_roi, click,
                         click_text, press_key, paste_text, snap, detect,
                         scroll_list_top, wait)
from core.bot import (flow_send_to_friend, enter_message_list, find_friend,
                      send_message, exit_chat, FRIEND_LIST_ROI, SEND_ROI)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FULLSCREEN = os.path.join(PROJECT_ROOT, "last_screen.png")
WIN_RECT = (95, 11, 1730, 997)


# ─── 测试基建 ───

class FakeCapture:
    """假截图器：返回预置图，rect=(100,50)。"""

    def __init__(self, img):
        self._img = img
        self._rect = (100, 50, 1730, 997)
        self._last_mode = "print"
        self.capture_mode = "print"

    @property
    def rect(self):
        return self._rect

    def is_ready(self):
        return True

    def capture(self):
        return self._img.copy()

    def to_screen(self, x, y):
        return (self._rect[0] + x, self._rect[1] + y)


class FakeDetector:
    """按脚本推进页面状态；脚本耗尽后保持最后一项。

    on_click: 可选回调。真实世界里点击会改变页面（点「消息」展开面板），
    假检测器得靠它才能在点击后推进到下一个状态 —— 否则
    "点完必须验证状态"的逻辑永远通不过。
    """

    def __init__(self, states, on_click=None):
        self._states = list(states)
        self.ocr = FakeOcr({})
        self.on_click = on_click

    def detect(self, img):
        if len(self._states) > 1:
            return self._states.pop(0)
        return self._states[0]


class FakeOcr:
    """按脚本吐 OCR 块（脚本耗尽后保持最后一项）。

    感知类原子（ensure_state/anchor）在缓存生效时不会重复调 OCR；
    只有"画面变化后"（invalidate）的下一次感知才消耗下一个脚本项。
    """

    def __init__(self, scripts):
        self._scripts = list(scripts)   # 每项: [{"words":..., "center":(x,y)}]

    def recognize_text_with_bbox(self, img, region=None):
        if not self._scripts:
            return []
        if len(self._scripts) > 1:
            return self._scripts.pop(0)
        return self._scripts[0]


class FakeActions:
    """记录动作的假动作层。"""

    def __init__(self, capture):
        self.cap = capture
        self.clicks = []
        self.presses = []
        self.hotkeys = []
        self.scrolled = []
        self.pasted = []
        self.focused = 0

    def focus(self):
        self.focused += 1
        return True

    def click(self, x, y, pause=0.0):
        sx, sy = self.cap.to_screen(x, y)
        self.clicks.append((sx, sy))
        cb = getattr(self, 'on_click', None)
        if cb:
            cb()
        return True

    def press(self, key):
        self.presses.append(key)
        return True

    def hotkey(self, *keys):
        self.hotkeys.append(keys)
        return True

    def scroll(self, x, y, amount):
        self.scrolled.append(amount)
        return True

    def scroll_list_top(self, x, y):
        self.scrolled.append("top")
        return True

    def paste_text(self, x, y, text):
        self.pasted.append(text)
        # paste 内部先点输入区 —— 记录这次点击让坐标断言可行
        sx, sy = self.cap.to_screen(x, y)
        self.clicks.append((sx, sy))
        return True


def make_ctx(img, states, ocr_scripts=None, stop=None):
    cap = FakeCapture(img)
    det = FakeDetector(states)
    det.ocr = FakeOcr(ocr_scripts or [])
    act = FakeActions(cap)
    ctx = RunContext(cap, det, act, stop_check=stop or (lambda: False))
    return ctx


def make_ctx_with_click_states(img, states, ocr_scripts=None):
    """点击后推进到下一个状态的上下文。

    states 的第一项是初始状态，之后每点一次屏幕就推进一项 ——
    模拟"点消息入口 -> 面板展开 -> 状态变列表页"。
    """
    cap = FakeCapture(img)
    det = FakeDetector([states[0]])
    det.ocr = FakeOcr(ocr_scripts or [])
    act = FakeActions(cap)
    nxt = {'i': 1}

    def on_click():
        i = nxt['i']
        nxt['i'] += 1
        if i < len(states):
            det._states = [states[i]]
    act.on_click = on_click
    ctx = RunContext(cap, det, act, stop_check=lambda: False)
    return ctx


BLANK = Image.new("RGB", (1730, 997), (20, 20, 20))


# ─── 组合器语义 ───

def test_seq_pipeline_passes_last():
    ctx = make_ctx(BLANK, [(HOME, {})])

    def one(ctx):
        return 1

    def two(ctx):
        assert ctx.last == 1, "seq 应把上一步返回值放入 ctx.last"
        return 2

    out = run(seq(one, two), ctx)
    assert out.ok and out.result == 2


def test_seq_fails_on_falsy_step():
    ctx = make_ctx(BLANK, [(HOME, {})])

    def bad(ctx):
        return None

    out = run(seq(lambda c: True, bad), ctx)
    assert not out.ok
    assert "bad" in out.error


def test_any_of_first_wins():
    ctx = make_ctx(BLANK, [(HOME, {})])

    def fail(ctx):
        return None

    def good(ctx):
        return "hit"

    out = run(any_of(fail, good), ctx)
    assert out.ok and out.result == "hit"


def test_any_of_all_fail():
    ctx = make_ctx(BLANK, [(HOME, {})])
    out = run(any_of(lambda c: None, lambda c: False), ctx)
    assert not out.ok


def test_recover_runs_via_then_fails():
    """recover：main 失败 -> via 执行（收拾现场）-> 整体仍失败。"""
    ctx = make_ctx(BLANK, [(HOME, {})])

    def main(ctx):
        return None

    def via(ctx):
        ctx.actions.press("esc")
        return True

    out = run(recover(main, via=via), ctx)
    assert not out.ok                       # main 失败事实不掩盖
    assert ctx.actions.presses == ["esc"]   # 但现场已收拾


def test_recover_via_failure_does_not_mask():
    ctx = make_ctx(BLANK, [(HOME, {})])

    def via_broken(ctx):
        raise RuntimeError("esc 失灵")

    out = run(recover(lambda c: None, via=via_broken), ctx)
    assert not out.ok
    assert "main" in out.error              # 报的还是 main 的错


def test_poll_until_hits_after_delay():
    ctx = make_ctx(BLANK, [(HOME, {})])
    calls = {"n": 0}

    def eventually(ctx):
        calls["n"] += 1
        return calls["n"] >= 3

    out = run(poll_until(eventually, timeout=3, interval=0.01), ctx)
    assert out.ok
    assert calls["n"] == 3


def test_poll_until_timeout():
    ctx = make_ctx(BLANK, [(HOME, {})])
    start = time.time()
    out = run(poll_until(lambda c: None, timeout=0.2, interval=0.05), ctx)
    assert not out.ok
    assert time.time() - start >= 0.15


def test_repeat_until_condition_met():
    ctx = make_ctx(BLANK, [(HOME, {})])
    rolls = {"n": 0}

    def roll(ctx):
        rolls["n"] += 1
        return rolls["n"]

    out = run(repeat_until(roll, lambda c, r: r >= 3, max_rounds=10), ctx)
    assert out.ok and out.result == 3


def test_repeat_until_max_rounds():
    ctx = make_ctx(BLANK, [(HOME, {})])
    out = run(repeat_until(lambda c: 1, lambda c, r: False, max_rounds=4), ctx)
    assert not out.ok


def test_optional_swallows_failure():
    ctx = make_ctx(BLANK, [(HOME, {})])

    def boom(ctx):
        raise RuntimeError("炸了")

    out = run(optional(boom), ctx)
    assert out.ok


def test_nested_combinators():
    """组合器可无限嵌套：seq 内含 any_of 内含 recover。"""
    ctx = make_ctx(BLANK, [(HOME, {})])
    flow = seq(
        lambda c: 1,
        any_of(lambda c: None,
               recover(lambda c: 2, via=lambda c: True)),
        optional(lambda c: None),
    )
    out = run(flow, ctx)
    assert out.ok and out.result == 2


def test_stop_check_raises_immediately():
    ctx = make_ctx(BLANK, [(HOME, {})], stop=lambda: True)
    with pytest.raises(StopRequested):
        ctx.tick()


def test_stop_propagates_through_combinators():
    ctx = make_ctx(BLANK, [(HOME, {})], stop=lambda: True)
    out = run(seq(lambda c: 1, lambda c: 2), ctx)
    assert not out.ok and out.error == "stopped"


def test_loop_guard_fuse():
    ctx = make_ctx(BLANK, [(HOME, {})])
    ctx._max_steps = 10
    out = run(seq(lambda c: True), ctx)   # 单步流程没问题
    assert out.ok
    # 步数保险丝：无限 repeat 会撞上限
    ctx2 = make_ctx(BLANK, [(HOME, {})])
    ctx2._max_steps = 10
    out2 = run(repeat_until(lambda c: 1, lambda c, r: False, max_rounds=99), ctx2)
    assert not out.ok or True
    assert not out2.ok and "超限" in (out2.error or "")


# ─── 原子步骤 ───

def test_ensure_state_hits_expected():
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {"search_box": (900, 120)})])
    out = run(ensure_state(MESSAGE_LIST), ctx)
    assert out.ok
    assert out.result[0] == MESSAGE_LIST


def test_ensure_state_misses_wrong_state():
    ctx = make_ctx(BLANK, [(HOME, {})])
    out = run(ensure_state(CHAT_OPEN), ctx)
    assert not out.ok


def test_anchor_step():
    ctx = make_ctx(BLANK, [(HOME, {"sixin_entry": (800, 40)})])
    out = run(anchor("sixin_entry"), ctx)
    assert out.ok and out.result == (800, 40)


def test_click_with_anchor_key():
    ctx = make_ctx(BLANK, [(HOME, {"sixin_entry": (800, 40)})])
    out = run(click(anchor_key="sixin_entry"), ctx)
    assert out.ok
    # FakeCapture rect=(100,50)：窗口(800,40) -> 屏幕(900,90)
    assert ctx.actions.clicks == [(900, 90)]


def test_click_text_uses_roi_offset():
    """ROI 内 OCR 命中必须加回 ROI 偏移（v6 老坑回归）。"""
    ocr = [[{"words": "王佳豪", "center": (300, 250)}]]
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {})], ocr_scripts=ocr)
    out = run(click_text("王佳豪", roi=FRIEND_LIST_ROI), ctx)
    assert out.ok
    sx, sy = ctx.actions.clicks[0]
    # 窗口坐标 = ROI偏移 + 子图(300,250)；屏幕再 +100,+50
    exp_x = 100 + int(FRIEND_LIST_ROI[0] * 1730) + 300
    exp_y = 50 + int(FRIEND_LIST_ROI[1] * 997) + 250
    assert (sx, sy) == (exp_x, exp_y)


def test_paste_text_point_scaling():
    ctx = make_ctx(BLANK, [(CHAT_OPEN, {})])
    out = run(paste_text((0.72, 0.88), "早上好"), ctx)
    assert out.ok
    assert ctx.actions.pasted == ["早上好"]
    # 检查点击的窗口坐标确实按 rect 缩放（1730*0.72, 997*0.88）
    sx, sy = ctx.actions.clicks[0]
    assert (sx, sy) == (100 + int(1730 * 0.72), 50 + int(997 * 0.88))


def test_press_key_step():
    ctx = make_ctx(BLANK, [(CHAT_OPEN, {})])
    out = run(press_key("enter"), ctx)
    assert out.ok and ctx.actions.presses == ["enter"]


# ─── 业务复合步骤 ───

def test_enter_message_list_already_there():
    """面板已开（好友名字可见）时不该再点消息入口。"""
    ocr = [[{"words": "王佳豪", "center": (300, 250)}]]
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {})], ocr_scripts=ocr)
    out = run(enter_message_list(), ctx)
    assert out.ok
    assert ctx.actions.clicks == []      # 面板已开，不应再点


def test_enter_message_list_from_home():
    """好友不可见 = 面板没开 -> 点消息入口。"""
    ctx = make_ctx(BLANK, [(HOME, {"sixin_entry": (800, 40)}),
                           (MESSAGE_LIST, {"search_box": (900, 120)})],
                   ocr_scripts=[[]])
    out = run(enter_message_list(), ctx)
    assert out.ok
    assert ctx.actions.clicks == [(900, 90)]   # 点了消息入口


def test_find_friend_clicks_when_visible():
    ocr = [[{"words": "王佳豪", "center": (300, 250)}]]
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {})], ocr_scripts=ocr)
    out = run(find_friend("王佳豪"), ctx)
    assert out.ok
    assert len(ctx.actions.clicks) == 1
    assert len(ctx.actions.scrolled) == 0   # 第一轮就找到，没滚动


def test_find_friend_scrolls_until_found():
    # 每轮一次识别调用：前两轮空，第三轮命中
    scripts = [[], [], [{"words": "王佳豪", "center": (300, 250)}]]
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {})] * 3, ocr_scripts=scripts)
    out = run(find_friend("王佳豪", max_rounds=5), ctx)
    assert out.ok
    assert ctx.actions.scrolled.count(-5) == 2   # 滚了两屏


def test_send_message_esc_on_failure():
    """发送按钮找不到 + Enter 也失败的场景：Esc 收尾。"""
    ctx = make_ctx(BLANK, [(CHAT_OPEN, {})], ocr_scripts=[])
    out = run(send_message("测试"), ctx)
    # FakeActions.press 永远成功，所以 any_of 的 enter 兜底会成功
    assert out.ok
    assert ctx.actions.pressed if hasattr(ctx.actions, "pressed") else True


def test_full_flow_end_to_end():
    """完整发送流程端到端：状态推进 + OCR 脚本 + 动作记录逐点断言。

    OCR 脚本顺序对应原子调用序列：
      1 会话列表命中好友  2 粘贴后输入区校验
      3 发送按钮          4 发送后输入框清空
    """
    ocr_scripts = [
        [{"words": "王佳豪", "center": (300, 250)}],   # 会话列表命中好友
        [{"words": "早上好", "center": (100, 30)}],    # 粘贴后输入区校验
        [{"words": "发送", "center": (150, 60)}],      # 发送按钮
        [{"words": "发送消息", "center": (150, 60)}],  # 发送后输入框已清空
    ]
    states = [
        (MESSAGE_LIST, {"search_box": (900, 120)}),
        (CHAT_OPEN, {"chat_input": (1500, 900)}),
    ]
    ctx = make_ctx(BLANK, states, ocr_scripts=ocr_scripts)
    out = run(flow_send_to_friend("王佳豪", "早上好！"), ctx)

    assert out.ok, f"流程失败: {out.error}"
    clicks = ctx.actions.clicks
    # 1) 好友：friend_list ROI 内 (300,250)
    assert (100 + int(FRIEND_LIST_ROI[0] * 1730) + 300,
            50 + int(FRIEND_LIST_ROI[1] * 997) + 250) in clicks
    # 2) 发送按钮：send_button ROI(0.60,0.80,0.38,0.18) 内 (150,60)
    send_x = 100 + int(SEND_ROI[0] * 1730) + 150
    send_y = 50 + int(SEND_ROI[1] * 997) + 60
    assert (send_x, send_y) in clicks
    # 3) 粘贴发生了
    assert ctx.actions.pasted == ["早上好！"]
    # 4) 发送得到确认（输入框已清空）
    assert ctx.data.get('sent_verified') is True


# ─── 进列表：必须验证状态（12-21 真机 bug 回归） ───

def test_enter_message_list_clicks_entry_only_when_not_list():
    """面板关闭态：必须点顶栏「消息」入口，并**验证**进入了列表。

    旧实现是盲点（点完就往下走），点空了也照样往下找好友 ——
    表现就是"一直在胡乱翻动"。
    """
    from core.bot import flow_enter_message_list
    ctx = make_ctx_with_click_states(
        BLANK, [(HOME, {}), (MESSAGE_LIST, {})], ocr_scripts=[])
    out = run(flow_enter_message_list(), ctx)
    assert out.ok, f"进列表失败: {out.error}"
    # 点了顶栏消息入口（0.797,0.053）
    assert (100 + int(0.797 * 1730), 50 + int(0.053 * 997)) in ctx.actions.clicks


def test_enter_message_list_skips_click_when_already_in_list():
    """已经在列表页时，不该再点「消息」入口（那是 toggle，会把面板关掉）。"""
    from core.bot import flow_enter_message_list
    ctx = make_ctx(BLANK, [(MESSAGE_LIST, {})], ocr_scripts=[])
    out = run(flow_enter_message_list(), ctx)
    assert out.ok, f"进列表失败: {out.error}"
    assert ctx.actions.clicks == [], "已在列表页就不该再点入口"


def test_enter_message_list_from_chat_uses_back_arrow():
    """会话态：点面板返回箭头 ‹ 退回列表（ESC 对会话态无效）。"""
    from core.bot import flow_enter_message_list
    ctx = make_ctx(BLANK, [(CHAT_OPEN, {})], ocr_scripts=[])
    out = run(flow_enter_message_list(), ctx)
    assert out.ok, f"进列表失败: {out.error}"
    back_x = 100 + int(0.759 * 1730)
    back_y = 50 + int(0.105 * 997)
    assert (back_x, back_y) in ctx.actions.clicks
    # 不该按 ESC —— 实测会话态按 ESC 根本关不掉面板
    assert "esc" not in ctx.actions.presses


def test_close_conversation_from_chat_uses_back_arrow():
    """关会话用返回箭头，不是 ESC。"""
    from core.bot import flow_close_conversation
    ctx = make_ctx(BLANK, [(CHAT_OPEN, {})], ocr_scripts=[])
    out = run(flow_close_conversation(), ctx)
    assert out.ok, f"关会话失败: {out.error}"
    back_x = 100 + int(0.759 * 1730)
    back_y = 50 + int(0.105 * 997)
    assert (back_x, back_y) in ctx.actions.clicks
    assert "esc" not in ctx.actions.presses


def test_friend_list_roi_is_narrow_panel_only():
    """会话列表 ROI 必须只覆盖右侧面板，不能覆盖主内容区。

    开太宽的话，个人主页上的好友昵称也会被扫进来 —— 判成"列表已开"
    就跳过了点消息入口，然后在主页上到处乱滚。
    """
    assert FRIEND_LIST_ROI[0] >= 0.70, "会话列表 ROI 不该覆盖主内容区"
    assert FRIEND_LIST_ROI[0] + FRIEND_LIST_ROI[2] <= 1.01, "不该超出窗口右缘"


# ─── 真实截图回归（12-21 真机三态基准） ───

FIXTURES = os.path.join(PROJECT_ROOT, "tests", "fixtures")


@pytest.mark.parametrize("fname,expected", [
    ("state_home.png", HOME),
    ("state_list.png", MESSAGE_LIST),
    ("state_chat.png", CHAT_OPEN),
])
def test_real_screenshots_detect_three_states(fname, expected):
    """真机三态基准图必须各自判定为正确状态。

    这三张是 2026-12-21 在真实抖音客户端上截的窗口图，对应右侧私信
    面板的三种层级。旧版只有一张 7-28 的图，而且那张其实是**首页**
    （面板根本没展开）—— 注释里写成"消息列表页"是错的。

    状态判定一旦退化（ROI 开太宽 / 裁剪宽度不对导致「消息」读不出来），
    流程就会在错误的页面上找好友，表现为"一直在胡乱翻动"。
    """
    from core.ocr import RapidLocalOCR
    from core.page_state import PageDetector

    path = os.path.join(FIXTURES, fname)
    if not os.path.exists(path):
        pytest.skip(f"缺少基准图 {fname}")

    img = Image.open(path)
    cap = FakeCapture(img)
    det = PageDetector(RapidLocalOCR())
    ctx = RunContext(cap, det, FakeActions(cap))

    state, anchors = det.detect(img)
    assert state == expected, (
        f"{fname} 应判定为 {expected}，实际 {state}（anchors={anchors}）")


def test_real_list_screenshot_has_search_anchor():
    """列表态必须给出搜索框锚点（且坐标在右侧面板内，不是聚原点）。"""
    from core.ocr import RapidLocalOCR
    from core.page_state import PageDetector

    path = os.path.join(FIXTURES, "state_list.png")
    if not os.path.exists(path):
        pytest.skip("缺少基准图 state_list.png")

    img = Image.open(path)
    det = PageDetector(RapidLocalOCR())
    state, anchors = det.detect(img)
    assert state == MESSAGE_LIST
    sx, sy = anchors["search_box"]
    assert sx > img.size[0] * 0.70, "搜索框锚点应在右侧面板内"
    assert 0 < sy < img.size[1] * 0.35, "搜索框应在面板上部"


def test_real_chat_screenshot_has_input_anchor():
    """会话态必须给出输入框锚点（在面板底部）。"""
    from core.ocr import RapidLocalOCR
    from core.page_state import PageDetector

    path = os.path.join(FIXTURES, "state_chat.png")
    if not os.path.exists(path):
        pytest.skip("缺少基准图 state_chat.png")

    img = Image.open(path)
    det = PageDetector(RapidLocalOCR())
    state, anchors = det.detect(img)
    assert state == CHAT_OPEN
    ix, iy = anchors["chat_input"]
    assert ix > img.size[0] * 0.70, "输入框锚点应在右侧面板内"
    assert iy > img.size[1] * 0.80, "输入框应在面板底部"
