# -*- coding: utf-8 -*-
"""原子库：每个函数只做**一件**最小的事，可自由排列组合。

分工
----
core/steps.py     通用原子（click / press_key / paste_text / scroll_at …）
                   + 组合器（seq / any_of / recover / poll_until / optional …）
core/locators.py  定位策略（文字 / 模板图 / 锚点 / 坐标 + 降级链）
core/atoms.py     **本文件**：抖音场景的原子，全部单一语义
core/bot.py       流程 —— 只用上面的原子显式拼装，不含任何逻辑分支

「原子」的判定标准：这个函数**做一件事**，失败就返回 False/None，
不包含任何 if/else 的业务分支。业务流程里的所有判断
（例如「当前在消息列表页就跳过，否则点消息入口」）都必须写在
bot.py 的流程里，而不是藏在某个函数内部。

对比（反例，不要这样写）：
    def goto_message_list(ctx):        # ✗ 这不是原子，是个大块
        if state == MESSAGE_LIST: ...
        elif state == CHAT_OPEN: ...
        else: click(...)

正例（bot.py 里显式组合）：
    any_of(
        is_state(MESSAGE_LIST),                       # 已在列表页 -> 直接过
        seq(is_state(HOME),
            click_target('message_entry'),             # 点消息入口
            until(is_state(MESSAGE_LIST), 10)),
        seq(escape_back(), wait(1.2),                 # 兜底：未知页退回首页
            click_target('message_entry'),
            until(is_state(MESSAGE_LIST), 10)),
    )
"""
import logging
import time
from typing import Callable, Optional, Tuple

from core.locators import Locator, from_config
from core.page_state import (CHAT_OPEN, HOME, MESSAGE_LIST, ROI_CHAT_INPUT,
                             PageDetector, _find_text, _normalize, _ocr_blocks,
                             _roi_crop)
from core.steps import RunContext, StepError, _exec_one

logger = logging.getLogger(__name__)

Point = Tuple[int, int]


# ────────────────────────────── 定位目标（配置） ──────────────────────────────

def target_spec(name: str) -> dict:
    """取某个目标的配置片段（config.json 的 targets 段）。"""
    try:
        from core.config import config_store
        return (config_store.get().get('targets') or {}).get(name) or {}
    except Exception as e:
        logger.debug(f"读取 targets.{name} 失败: {e}")
        return {}


def effective_mode(spec: dict) -> str:
    """目标的识别模式：优先用目标自己的 mode，否则跟随全局配置。"""
    if spec.get('mode'):
        return spec['mode']
    try:
        from core.config import config_store
        return config_store.get().get('recognition_mode') or 'auto'
    except Exception:
        return 'auto'


def target_locator(name: str, mode: str = None) -> Optional[Locator]:
    """按目标名构造定位器（配置驱动的降级链）。"""
    spec = dict(target_spec(name))
    m = mode or effective_mode(spec)
    if m and m != 'auto':
        spec['mode'] = m
    loc = from_config(spec)
    if loc is None:
        logger.warning(f"目标 {name!r} 未配置定位方式")
    return loc


def target_roi(name: str, default=None):
    """取某个目标配置的 ROI。"""
    roi = target_spec(name).get('roi')
    return tuple(roi) if roi else default


# ────────────────────────────── 感知原子 ──────────────────────────────

def is_state(*states: str) -> Callable:
    """原子：断言当前页面状态属于给定集合之一。"""
    wanted = set(states)

    def _is_state(ctx: RunContext):
        state, _ = ctx.detect_current()
        if state in wanted:
            return state
        logger.debug(f"状态 {state} 不在 {sorted(wanted)} 中")
        return None
    _is_state.step_label = f"is_state({'|'.join(states)})"
    return _is_state


def click_target_and_wait(name: str, expect_states, timeout: float = 6.0,
                          settle: float = 1.0) -> Callable:
    """原子：点击一个目标，并轮询确认页面真的变成了期望状态。

    这是"先断言状态，再决定动作"的落实点。盲点（点了就往下走）会让
    后续步骤在错误的页面上执行 —— 实测中表现为"点完消息入口就开始在
    视频页里乱滚找好友"。

    expect_states 可以是单个状态字符串，也可以是状态集合。
    """
    if isinstance(expect_states, str):
        expect_states = (expect_states,)
    wanted = set(expect_states)

    def _click_and_wait(ctx: RunContext):
        loc = target_locator(name)
        if loc is None:
            return False
        pt = loc.find(ctx)
        if not pt:
            logger.info(f"点击 {name} 失败：所有策略都没找到")
            return False
        ok = ctx.actions.click(pt[0], pt[1])
        if not ok:
            return False
        ctx.invalidate()
        logger.info(f"点击 {name} @窗口{pt} ({loc.describe()})")

        # 轮询等页面切换（面板展开有动画/延迟）
        deadline = time.time() + timeout
        last_state = None
        while time.time() < deadline:
            time.sleep(settle)
            ctx.invalidate()
            state, _ = ctx.detect_current()
            last_state = state
            if state in wanted:
                logger.info(f"{name} 点击后状态 = {state}")
                return True
        logger.warning(f"{name} 点击后未进入 {sorted(wanted)}（实际 {last_state}）")
        return False
    _click_and_wait.step_label = f"click_target_and_wait({name})"
    return _click_and_wait


def is_not_state(*states: str) -> Callable:
    """原子：断言当前页面状态不属于给定集合（用来做前置排除）。"""
    unwanted = set(states)

    def _is_not_state(ctx: RunContext):
        state, _ = ctx.detect_current()
        if state not in unwanted:
            return state
        logger.debug(f"状态 {state} 不该出现在这一步")
        return None
    _is_not_state.step_label = f"is_not_state({'|'.join(states)})"
    return _is_not_state


def find_text(text, roi=None, exact: bool = False, out_key: str = None) -> Callable:
    """原子：在 ROI（窗口相对比例）内 OCR 找文字，返回窗口坐标。

    out_key: 找到时把坐标额外写入 ctx.data[out_key]。
    组合用法（找不到就继续往下滚）：
        repeat_until(
            any_of(
                seq(find_text('王佳豪', roi=ROI, out_key='_hit'), click_last()),
                scroll_by(-5, roi=ROI),
            ),
            condition=lambda ctx, ret: bool(ctx.data.get('_hit')),
        )
    """
    def _find(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            _clear_hit(ctx, out_key)
            return None
        W, H = img.size
        blocks = _ocr_blocks(_roi_crop(img, roi), ctx.detector.ocr)
        hit = _find_text(blocks, text, exact=exact)
        if not hit:
            _clear_hit(ctx, out_key)
            return None
        if roi:
            pt = (int(roi[0] * W + hit[0]), int(roi[1] * H + hit[1]))
        else:
            pt = (int(hit[0]), int(hit[1]))
        if out_key:
            ctx.data[out_key] = pt
        return pt
    _find.step_label = f"find_text({text!r})"
    return _find


def find_avatar(template_path: str, roi=None, threshold: float = 0.75,
                out_key: str = None) -> Callable:
    """原子：按头像/会话条目模板图定位（图像匹配方式识别好友）。

    好友昵称 OCR 认不出来时（昵称被备注覆盖、字体变了），
    用会话条目的头像模板图兜底。
    """
    from core.locators import TemplateLocator

    def _find(ctx: RunContext):
        loc = TemplateLocator(template_path, roi=roi, threshold=threshold)
        pt = loc.find(ctx)
        if pt:
            if out_key:
                ctx.data[out_key] = pt
        else:
            _clear_hit(ctx, out_key)
        return pt
    _find.step_label = f"find_avatar({template_path})"
    return _find


def _clear_hit(ctx: RunContext, out_key):
    """查找失败：清掉标记，并把管道里的旧坐标也清掉。

    不清 ctx.last 的话，后面 click_last() 会去点上一步残留的旧坐标 ——
    在「OCR 找不到 -> 模板图兜底」这种组合里会点到完全无关的位置。
    """
    if out_key:
        ctx.data.pop(out_key, None)
    ctx.last = None


def find_template(template_path: str, roi=None, threshold: float = 0.75) -> Callable:
    """原子：图片模板匹配定位，返回窗口坐标（匹配度不足返回 None）。

    文字识别失效时的备选：图标类目标（消息铃铛、发送按钮）没有文字。
    """
    from core.locators import TemplateLocator

    def _find(ctx: RunContext):
        loc = TemplateLocator(template_path, roi=roi, threshold=threshold)
        return loc.find(ctx)
    _find.step_label = f"find_template({template_path})"
    return _find


def find_target(name: str) -> Callable:
    """原子：按配置里的降级链定位一个目标（文字→模板→锚点→坐标）。

    用法：find_target('send_button')
    """
    def _find(ctx: RunContext):
        loc = target_locator(name)
        if loc is None:
            return None
        pt = loc.find(ctx)
        if pt:
            logger.info(f"定位 {name}: {loc.describe()} -> {pt}")
        else:
            logger.info(f"定位 {name} 失败（已尝试所有策略）")
        return pt
    _find.step_label = f"find_target({name})"
    return _find


def target_exists(name: str) -> Callable:
    """原子：目标是否能被定位到（只判断，不点击）。"""
    def _exists(ctx: RunContext):
        loc = target_locator(name)
        if loc is None:
            return False
        return bool(loc.find(ctx))
    _exists.step_label = f"target_exists({name})"
    return _exists


def any_friend_visible(roi=None) -> Callable:
    """原子：会话列表区里是否出现了任意一个已知好友的名字。

    roi 必须限定在**右侧面板的会话条目区**（ROI_CONV_LIST）。
    开太宽（比如覆盖整个右侧 0.30~1.00）会把个人主页上的好友昵称
    也算进来 —— 那是"正在看这个人的主页"，不是"会话列表里有这个人"，
    判成"面板已开"就会跳过点消息入口，然后在主页上到处乱滚。
    """
    def _visible(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            return False
        try:
            from core.config import config_store
            names = [f.get('nickname', '') for f in config_store.get_friends()]
        except Exception:
            names = []
        names = [n for n in names if n]
        if not names:
            return False
        blocks = _ocr_blocks(_roi_crop(img, roi), ctx.detector.ocr)
        joined = ' '.join(t for t, _ in blocks)
        for n in names:
            if _normalize(n) and _normalize(n) in _normalize(joined):
                return True
        return False
    _visible.step_label = "any_friend_visible"
    return _visible


def input_cleared(text: str = "") -> Callable:
    """原子：聊天输入框是否已清空（= 消息确实发出去了）。

    发送成功后占位提示「发送消息」会重新出现；反之若输入框里还留着
    消息文字，说明没发出去 —— 这种「假成功」以前会被当成成功写进记录。
    结论同时写入 ctx.data['sent_verified']。
    """
    def _cleared(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            ctx.data['sent_verified'] = False
            return False
        blocks = _ocr_blocks(_roi_crop(img, ROI_CHAT_INPUT), ctx.detector.ocr)
        ok = False
        if any(_find_text(blocks, w)
               for w in PageDetector.CHAT_INPUT_WORDS):
            ok = True
        else:
            head = probe_head(text)
            if head and head not in ' '.join(t for t, _ in blocks):
                ok = True
        ctx.data['sent_verified'] = ok
        return ok
    _cleared.step_label = "input_cleared"
    return _cleared


def probe_head(text: str) -> str:
    """消息的「探针片段」：取正文前几个字并去掉尾部标点。

    OCR 读到的输入框文字往往不含感叹号等标点
    （「早上好！」OCR 成「早上好」），不裁掉尾部标点就会匹配不上。
    """
    return (text or '').strip()[:6].rstrip('。！？!?，,、.；;：: ')


def probe_text_visible(text: str, roi=None) -> Callable:
    """原子：某段文字在指定区域内是否可见（用于粘贴校验）。"""
    def _visible(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            return False
        blocks = _ocr_blocks(_roi_crop(img, roi), ctx.detector.ocr)
        return text in ' '.join(t for t, _ in blocks)
    _visible.step_label = f"probe_text_visible({text!r})"
    return _visible


# ────────────────────────────── 行动原子 ──────────────────────────────

def click_last() -> Callable:
    """原子：点击上一步找到的坐标（管道：ctx.last）。

    用法：seq(find_text('发送', roi=SEND_ROI), click_last())
    """
    def _click(ctx: RunContext):
        pt = ctx.last
        if not isinstance(pt, (tuple, list)) or len(pt) < 2:
            logger.debug("click_last: 上一步没有产出坐标")
            return False
        ok = ctx.actions.click(int(pt[0]), int(pt[1]))
        if ok:
            ctx.invalidate()
            logger.info(f"点击 窗口({int(pt[0])},{int(pt[1])})")
        return ok
    _click.step_label = "click_last"
    return _click


def click_panel_back() -> Callable:
    """原子：点右侧面板标题行左侧的返回箭头 ‹（会话态 -> 会话列表态）。

    抖音 PC 私信面板是两级结构，实测**按 ESC 关不掉会话**（ESC 被
    页面其它逻辑吃掉，面板纹丝不动），只有点这个 ‹ 箭头才退回列表。

    箭头位置按窗口实际像素算：它在面板标题行的最左侧，
    面板左边界随窗口宽度变化，所以用比例 x 定位（面板占右侧约 1/4）。
    """
    def _back(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        x = int(0.759 * rect[2])
        y = int(0.105 * rect[3])
        ok = ctx.actions.click(x, y)
        if ok:
            ctx.invalidate()
            logger.info(f"点击面板返回箭头 @窗口({x},{y})")
        return ok
    _back.step_label = "click_panel_back"
    return _back


def click_panel_close() -> Callable:
    """原子：点右侧面板标题行右端的 × （关掉整个面板）。

    面板宽度固定（贴着窗口右边缘），所以 × 的位置用比例 x 定位。
    OCR 认不出这个叉号图标（会被读成「心」/「x」等），只能靠坐标。

    只在**会话列表态**用 —— 会话态的 × 位置不同，且那个位置有
    「复制链接」图标，用错会点到别的东西。
    """
    def _close(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        x = int(0.965 * rect[2])
        y = int(0.103 * rect[3])
        ok = ctx.actions.click(x, y)
        if ok:
            ctx.invalidate()
            logger.info(f"点击面板关闭按钮 @窗口({x},{y})")
        return ok
    _close.step_label = "click_panel_close"
    return _close


def click_at(point) -> Callable:
    """原子：点击指定的窗口坐标。"""
    def _click(ctx: RunContext):
        if not point:
            return False
        ok = ctx.actions.click(int(point[0]), int(point[1]))
        if ok:
            ctx.invalidate()
            logger.info(f"点击 窗口({int(point[0])},{int(point[1])})")
        return ok
    _click.step_label = f"click_at({point})"
    return _click


def click_target(name: str) -> Callable:
    """原子：按配置降级链定位并点击一个目标。

    识别方式写在 config.json 的 targets 段（文字/模板图/锚点/坐标），
    流程里不用关心用的是哪种。
    """
    def _click(ctx: RunContext):
        loc = target_locator(name)
        if loc is None:
            return False
        pt = loc.find(ctx)
        if not pt:
            logger.info(f"点击 {name} 失败：所有策略都没找到")
            return False
        ok = ctx.actions.click(pt[0], pt[1])
        if ok:
            ctx.invalidate()
        logger.info(f"点击 {name} @窗口{pt} ({loc.describe()})")
        return ok
    _click.step_label = f"click_target({name})"
    return _click


def press_key(key: str, settle: float = 0.4) -> Callable:
    """原子：按一个键。"""
    def _press(ctx: RunContext):
        ok = ctx.actions.press(key)
        if ok:
            time.sleep(settle)
            ctx.invalidate()
        return ok
    _press.step_label = f"press_key({key})"
    return _press


def focus_window() -> Callable:
    """原子：把抖音窗口置前（ESC 等按键需要焦点才生效）。"""
    def _focus(ctx: RunContext):
        ok = ctx.actions.focus()
        if ok:
            ctx.invalidate()
        return ok
    _focus.step_label = "focus_window"
    return _focus


def escape_back(settle: float = 1.2) -> Callable:
    """原子：ESC 退回上一个页面（退出沉浸式视频 / 关闭私信面板）。

    ESC 只发给前台窗口，所以先聚焦再按。
    """
    def _esc(ctx: RunContext):
        ctx.actions.focus()
        ctx.actions.press('esc')
        time.sleep(settle)
        ctx.invalidate()
        return True
    _esc.step_label = "escape_back"
    return _esc


def paste_at(text: str, point=None) -> Callable:
    """原子：把文本粘到指定点（窗口相对比例点）。

    point 省略时用 config 里 chat_input 的兜底坐标。
    """
    def _paste(ctx: RunContext):
        pt = point
        if pt is None:
            spec = target_spec('chat_input').get('point')
            if not spec:
                logger.error("chat_input 未配置兜底坐标，无法粘贴")
                return False
            pt = spec
        rect = ctx.capture.rect
        if not rect:
            return False
        ix = int(pt[0] * rect[2])
        iy = int(pt[1] * rect[3])
        ok = ctx.actions.paste_text(ix, iy, text)
        if ok:
            ctx.invalidate()
            logger.info(f"已粘贴消息 ({len(text)} 字) @窗口({ix},{iy})")
        return ok
    _paste.step_label = f"paste_at({len(text)}字)"
    return _paste


def scroll_by(amount: int, roi=None) -> Callable:
    """原子：在 ROI 中心滚动（amount 负 = 向下）。"""
    def _scroll(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        if roi:
            cx = int((roi[0] + roi[2] / 2) * rect[2])
            cy = int((roi[1] + roi[3] / 2) * rect[3])
        else:
            cx, cy = rect[2] // 2, rect[3] // 2
        ok = ctx.actions.scroll(cx, cy, amount)
        if ok:
            ctx.invalidate()
        return ok
    _scroll.step_label = f"scroll_by({amount})"
    return _scroll


def scroll_to_top(roi=None, rounds: int = 3) -> Callable:
    """原子：在 ROI 处滚回顶部。"""
    def _top(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        if roi:
            cx = int((roi[0] + roi[2] / 2) * rect[2])
            cy = int((roi[1] + roi[3] / 2) * rect[3])
        else:
            cx, cy = rect[2] // 2, rect[3] // 2
        ok = ctx.actions.scroll_list_top(cx, cy, rounds=rounds)
        if ok:
            ctx.invalidate()
        return ok
    _top.step_label = "scroll_to_top"
    return _top


def wait(seconds: float) -> Callable:
    """原子：等待。"""
    def _wait(ctx: RunContext):
        time.sleep(seconds)
        ctx.invalidate()
        return True
    _wait.step_label = f"wait({seconds}s)"
    return _wait
