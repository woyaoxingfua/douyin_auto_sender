# -*- coding: utf-8 -*-
"""原子步骤工具箱（v7.1）—— 把自动化拆到"每步都是原子"。

用法直观到像写菜谱：

    flow = seq(
        ensure_window(hwnd_or_title="抖音"),
        ensure_state(HOME, "先回首页"),
        click(anchor="sixin_entry"),
        ensure_state(CHAT_OPEN, "点完应在聊天页"),
        paste_text(INPUT_POINT, message),
        any_of(click_text("发送"), press_key("enter")),
        recover(ensure_state(MESSAGE_LIST), via=press_key("esc")),
    )

三种"步骤"：
  原子步骤  可调用对象（Callable[[RunContext], object]）——最小的、不可再分的
            一件事：截一张图 / 断言一个状态 / 点一个坐标 / 按一个键。
  组合器    也返回"步骤"（高阶函数）—— seq / any_of / recover / poll_until /
            repeat_until / optional。组合器可以无限嵌套，组合出的"复合步骤"
            在外层看来与原子步骤无差别。
  断言步骤  返回 falsy 视为"未达成"（False/None/空列表），真值返回其本身
            （list/dict/坐标元组会被后继步骤通过 ctx.last 取到）。

统一约定：
  - 每个步骤的返回值写入 ctx.last；ctx.step_name 记录当前步骤名（诊断）。
  - RunContext 携带 capture/detector/actions（窗口三件套）与共享数据 data。
  - StopCheck：每步执行前检查，停止即抛 StopRequested —— 组合器不用管停止，
    异常一路自然向上冒出。
  - 保险丝：单次 run() 内原子步数上限（防步骤环死循环）。
  - run() 返回 StepOutcome（ok + steps 账本 + result）而不是异常风暴。
"""
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.actions import WindowActions
from core.page_state import (PageDetector, HOME, MESSAGE_LIST, CHAT_OPEN,
                             UNKNOWN, ROI_CHAT_INPUT,
                             _roi_crop, _ocr_blocks, _find_text)
from core.window_capture import WindowCapture, find_douyin_hwnd

logger = logging.getLogger(__name__)


# ─── 异常与停止 ───

class StepError(Exception):
    """步骤执行失败（recover 捕获它）。"""


class StopRequested(Exception):
    """外部停止信号（不捕获，直接冒出终止整个流程）。"""


# ─── 运行上下文 ───

class RunContext:
    """一次流程运行的共享状态。

    三件套（capture/detector/actions）由 prepare() 产出；
    data 是自由读写区（组合流程传业务数据）；
    last 是"上一步的返回值"（断言产出坐标 -> 点击消费坐标，像管道一样接）。

    截图缓存：click/anchor 等多原子组合若各自截图，同一画面会被 OCR 多次
    （浪费且状态推进错位）。invalidate() 在任何"会改变画面"的动作后调用。
    """

    SNAPSHOT_TTL = 1.0   # 截图缓存秒数：超过视为过期重新截

    def __init__(self, capture, detector, actions,
                 stop_check: Optional[Callable[[], bool]] = None):
        self.capture = capture
        self.detector = detector
        self.actions = actions
        self.stop_check = stop_check or (lambda: False)
        self.data: Dict[str, Any] = {}
        self.last: Any = None
        self.step_name: str = ""
        self._step_counter = 0
        self._max_steps = 500   # 单次 run 保险丝
        # 截图/识别缓存
        self._snap_at: float = -1e9
        self._snap_img: Any = None
        self._detect_at: float = -1e9
        self._detect_result: Any = None

    # ─── 截图/识别缓存 ───

    def snapshot(self, max_age: Optional[float] = None):
        """带缓存的截图：同一画面在 TTL 内只截一次。"""
        age = time.time() - self._snap_at
        if self._snap_img is not None and age < (max_age or self.SNAPSHOT_TTL):
            return self._snap_img
        img = self.capture.capture()
        self._snap_img = img
        self._snap_at = time.time()
        if img is not None:
            self.invalidate_detect()
        return img

    def invalidate(self):
        """画面已被动作改变（点击/按键/滚动后调用）：截图与识别缓存全部失效。"""
        self._snap_img = None
        self._snap_at = -1e9
        self.invalidate_detect()

    def invalidate_detect(self):
        self._detect_result = None
        self._detect_at = -1e9

    def detect_current(self):
        """带缓存的页面识别：同画面只 OCR 一次。"""
        if self._detect_result is not None \
                and time.time() - self._detect_at < self.SNAPSHOT_TTL:
            return self._detect_result
        img = self.snapshot()
        if img is None:
            return (None, {})
        result = self.detector.detect(img)
        self._detect_result = result
        self._detect_at = time.time()
        return result

    def tick(self):
        """每执行一个原子步骤前调用：停止检查 + 步数保险丝。"""
        if self.stop_check():
            raise StopRequested()
        self._step_counter += 1
        if self._step_counter > self._max_steps:
            raise StepError(f"步骤数超限({self._max_steps})，疑似流程死循环")


class StepOutcome:
    """run() 的返回值：ok / 账本 / 最后产出。"""

    def __init__(self, ok: bool, steps: List[Dict[str, Any]], result: Any,
                 error: Optional[str] = None):
        self.ok = ok
        self.steps = steps          # [{"step": 名, "ok": bool, "ms": int, "ret": ...}]
        self.result = result
        self.error = error

    def __repr__(self):
        return f"<StepOutcome ok={self.ok} steps={len(self.steps)}>"


# ─── 三件套准备 ───

def prepare(hwnd: Optional[int] = None, timeout: float = 10.0,
            stop_check: Optional[Callable[[], bool]] = None) -> RunContext:
    """绑定抖音窗口并构建三件套（capture/detector/actions）。

    OCR 引擎按配置选：rapidocr(本地) / baidu(百度云) / none(不用 OCR)。
    """
    if hwnd:
        cap = WindowCapture(hwnd)
    else:
        cap = WindowCapture.find_douyin(timeout=timeout)
    if cap is None:
        raise StepError(f"未找到抖音窗口（{timeout}s）")
    from core.ocr import create_ocr_engine
    from core.config import config_store
    cfg = config_store.get()
    engine = (cfg.get('ocr_engine') or 'rapidocr').strip().lower()
    ocr = create_ocr_engine(engine,
                             cfg.get('ocr_api_key', ''),
                             cfg.get('ocr_secret_key', ''))
    detector = PageDetector(ocr)
    actions = WindowActions(cap)
    return RunContext(cap, detector, actions, stop_check=stop_check)


# ══════════════════════════════════════════════════
#  组合器（返回"步骤"的高阶函数，可无限嵌套）
# ══════════════════════════════════════════════════

def _name_of(step, fallback: str) -> str:
    return getattr(step, "__name__", None) or getattr(step, "step_label", None) or fallback


def seq(*steps, label: Optional[str] = None):
    """顺序组合：依次执行，任一步失败（返回 falsy 或抛 StepError）即整体失败。

    管道语义：每步返回值写入 ctx.last 供下一步消费；
    返回 PASSTHROUGH 的"过程性步骤"（如 optional）不覆盖 ctx.last。

    optional 步骤是例外：它失败不中断序列（由 optional 自己吞掉异常），
    但返回值仍是 falsy，这样它被放进 any_of / repeat_until 时不会短路 ——
    早期实现失败也返回 truthy 哨兵，会让 any_of 直接判定成功。
    """
    def _seq(ctx: RunContext):
        for step in steps:
            ctx.tick()
            ret = _exec_one(ctx, step)
            optional_step = getattr(step, 'is_optional', False)
            if not ret and not optional_step:
                raise StepError(f"seq[{_name_of(step, '?')}] 返回 {ret!r}")
            if ret and ret is not PASSTHROUGH:
                ctx.last = ret
        return ctx.last
    _seq.step_label = label or f"seq({len(steps)})"
    return _seq


def any_of(*steps, label: Optional[str] = None):
    """择一组合：按序尝试，第一个成功的返回值即整体返回值；全失败则抛 StepError。

    典型用法：any_of(click_text('发送'), press_key('enter'))
    """
    def _any(ctx: RunContext):
        errors = []
        for step in steps:
            ctx.tick()
            try:
                ret = _exec_one(ctx, step)
                if ret:
                    if ret is not PASSTHROUGH:
                        ctx.last = ret
                    return ret
            except StepError as e:
                errors.append(str(e))
        raise StepError(f"any_of 全部失败: {errors[:3]}")
    _any.step_label = label or f"any_of({len(steps)})"
    return _any


def recover(main, via, label: Optional[str] = None):
    """恢复组合：main 失败时执行 via 补救，然后整体仍判失败。

    用途：发送失败 -> 按 Esc 退出聊天，不留悬空会话影响下一个好友。
    via 成功与否改变不了 main 的失败结局，但保证环境被收拾干净。
    """
    def _recover_impl(ctx: RunContext):
        try:
            ctx.tick()
            ret = _exec_one(ctx, main)
            if ret:
                return ret
            err = f"main[{_name_of(main, '?')}] 返回 falsy"
        except StopRequested:
            raise
        except Exception as e:
            err = f"main 异常: {e}"
        # 走到这里 main 已失败：补救（补救失败只记日志，不掩盖原错误）
        try:
            ctx.tick()
            _exec_one(ctx, via)
        except StopRequested:
            raise
        except Exception as e2:
            logger.warning(f"recover 补救步骤也失败: {e2}")
        raise StepError(f"recover 失败（已尝试补救）: {err}")
    _recover_impl.step_label = label or f"recover({_name_of(main, 'main')})"
    return _recover_impl


def poll_until(step, timeout: float, interval: float = 0.4,
               label: Optional[str] = None):
    """轮询组合：反复执行 step 直到返回真值或超时。

    典型用途：等页面切换完成（页面切换有动画/延迟）。
    超时抛 StepError（可被外层 recover 接住）。
    """
    def _poll(ctx: RunContext):
        start = time.time()
        while time.time() - start < timeout:
            ctx.tick()
            try:
                ret = _exec_one(ctx, step)
            except StopRequested:
                raise
            except Exception:
                ret = None
            if ret:
                ctx.last = ret
                return ret
            time.sleep(interval)
        raise StepError(f"poll_until 超时({timeout}s): {_name_of(step, '?')}")
    _poll.step_label = label or f"poll_until({_name_of(step, '?')}, {timeout}s)"
    return _poll


def repeat_until(step, condition=None, max_rounds: int = 10,
                 label: Optional[str] = None):
    """重复组合：执行 step，直到 condition(ctx, ret) 为真或达到上限。

    典型用途：向下滚动列表找好友——每轮"截图+OCR找名字"，
    condition 判断"找到了没"，找不到由 step 内部滚动。
    超过 max_rounds 抛 StepError。

    condition 缺省为"step 返回真值"。
    """
    if condition is None:
        condition = lambda ctx, ret: bool(ret)

    def _repeat(ctx: RunContext):
        last_ret = None
        for i in range(max_rounds):
            ctx.tick()
            ret = _exec_one(ctx, step)
            last_ret = ret
            if ret and condition(ctx, ret):
                ctx.last = ret
                return ret
        raise StepError(f"repeat_until 达上限({max_rounds}轮): "
                        f"{_name_of(step, '?')}")
    _repeat.step_label = label or f"repeat_until({_name_of(step, '?')})"
    return _repeat


# 管道哨兵：过程性步骤（optional 等）返回它，表示"我不产出业务值"，
# seq 拿到它不会覆盖 ctx.last（保护前一步的业务结果）。
PASSTHROUGH = object()


def optional(step, label: Optional[str] = None):
    """可选组合：step 失败视为成功（不中断所在序列）。

    失败返回 None（falsy），这样放进 any_of / repeat_until 时不会短路；
    成功则返回 step 的产出。放进 seq 中时失败不中断序列，且不会覆盖
    ctx.last（由 is_optional 标记告知 seq）。
    """
    def _opt(ctx: RunContext):
        ctx.tick()
        try:
            ret = _exec_one(ctx, step)
            return ret if ret else None
        except StopRequested:
            raise
        except Exception:
            return None
    _opt.step_label = label or f"optional({_name_of(step, '?')})"
    _opt.is_optional = True
    return _opt


# ─── 步骤执行内核 ───

def _exec_one(ctx: RunContext, step) -> Any:
    """执行单个步骤（原子或复合），统一异常语义。

    - StopRequested 原样冒出（没人该吞停止信号）
    - 其他异常包成 StepError（让 recover/any_of 按"步骤失败"处理）
    """
    ctx.step_name = _name_of(step, "step")
    try:
        return step(ctx)
    except StopRequested:
        raise
    except StepError:
        raise
    except Exception as e:
        raise StepError(f"{type(e).__name__}: {e}") from e


def run(step, ctx: RunContext, record: Optional[List[Dict]] = None) -> StepOutcome:
    """执行一个流程（顶层入口），返回 StepOutcome 而不是抛异常。

    record: 可选外部账本（None 则只记录在 outcome.steps）。
    """
    steps_log: List[Dict[str, Any]] = record if record is not None else []
    start = time.time()
    try:
        ret = _exec_one(ctx, step)
        # optional 失败（返回 None）不算失败 —— "这一步做不做都行"。
        # 但它在 any_of / repeat_until 里必须保持 falsy，不能短路后续分支。
        ok = (ret is PASSTHROUGH or bool(ret)
              or (ret is None and getattr(step, 'is_optional', False)))
        outcome = StepOutcome(ok, steps_log, ret,
                              None if ok else f"流程返回 falsy: {ret!r}")
    except StopRequested:
        logger.info("[STOP] 流程被外部停止")
        outcome = StepOutcome(False, steps_log, None, "stopped")
    except StepError as e:
        outcome = StepOutcome(False, steps_log, None, str(e))
    steps_log.append({"step": f"TOTAL({ctx._step_counter})", "ok": outcome.ok,
                      "ms": int((time.time() - start) * 1000),
                      "ret": outcome.error})
    return outcome


# ══════════════════════════════════════════════════
#  原子步骤（每个只做一件最小的事）
# ══════════════════════════════════════════════════

# ---- 感知类 ----

def snap() -> Callable[[RunContext], Any]:
    """截一张图，返回 PIL Image（写入 ctx.last）。"""
    def _snap(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            raise StepError("截图失败（窗口可能最小化）")
        return img
    _snap.step_label = "snap"
    return _snap


def detect() -> Callable[[RunContext], Tuple[str, Dict]]:
    """识别页面状态，返回 (state, anchors)。"""
    def _detect(ctx: RunContext):
        state, anchors = ctx.detect_current()
        if state is None:
            raise StepError("截图失败")
        return (state, anchors) if state != UNKNOWN else None
    _detect.step_label = "detect"
    return _detect


def ensure_state(expected: str, why: str = "") -> Callable[[RunContext], Tuple[str, Dict]]:
    """断言页面处于指定状态（带轮询：等动画/加载完成）。"""
    def _ensure(ctx: RunContext):
        state, anchors = ctx.detect_current()
        if state is None:
            return None
        if state == expected:
            ctx.data["last_state"] = state
            return (state, anchors)
        logger.debug(f"ensure_state({expected}) 当前={state} {why}")
        return None
    _ensure.step_label = f"ensure_state({expected})"
    return _ensure


def anchor(key: str) -> Callable[[RunContext], Tuple[int, int]]:
    """取当前页面锚点坐标（如 sixin_entry / chat_exit）。"""
    def _anchor(ctx: RunContext):
        _state, anchors = ctx.detect_current()
        if not anchors:
            return None
        pt = anchors.get(key)
        return tuple(pt) if pt else None
    _anchor.step_label = f"anchor({key})"
    return _anchor


def find_text_in_roi(text: str, roi, exact: bool = False) \
        -> Callable[[RunContext], Tuple[int, int]]:
    """在窗口相对 ROI 内 OCR 找文字，返回窗口坐标（找不到返回 None）。"""
    def _find(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            return None
        W, H = img.size
        sub = _roi_crop(img, roi)
        blocks = _ocr_blocks(sub, ctx.detector.ocr)
        hit = _find_text(blocks, text, exact=exact)
        if not hit:
            return None
        return (int(roi[0] * W + hit[0]), int(roi[1] * H + hit[1]))
    _find.step_label = f"find_text_in_roi({text!r})"
    return _find


# ---- 行动类 ----

def click(point: Optional[Tuple[int, int]] = None, anchor_key: Optional[str] = None) \
        -> Callable[[RunContext], bool]:
    """点击。point 直接给窗口坐标；anchor_key 从当前页面锚点取。"""
    def _click(ctx: RunContext):
        pt = point
        if pt is None and anchor_key:
            pt = _take_anchor(ctx, anchor_key)
        if not pt:
            return False
        ok = ctx.actions.click(pt[0], pt[1])
        if ok:
            ctx.invalidate()   # 点击改变画面，截图/识别缓存失效
        return ok
    _click.step_label = f"click({anchor_key or point})"
    return _click


def click_text(text: str, roi=None, exact: bool = False) -> Callable[[RunContext], bool]:
    """找到文字并点击（find + click 的便利组合）。

    exact=True 要求 OCR 块与文字完全相等 —— 发送按钮是「发送」，
    而输入框占位提示是「发送消息」，子串匹配会点错地方。
    """
    def _click_text(ctx: RunContext):
        finder = find_text_in_roi(text, roi, exact=exact) if roi \
            else find_text_on_window(text, exact=exact)
        pt = finder(ctx)
        if not pt:
            return False
        ok = ctx.actions.click(pt[0], pt[1])
        if ok:
            ctx.invalidate()
        return ok
    _click_text.step_label = f"click_text({text!r})"
    return _click_text


def find_text_on_window(text: str, exact: bool = False) \
        -> Callable[[RunContext], Tuple[int, int]]:
    """整窗 OCR 找文字，返回窗口坐标。"""
    def _find_full(ctx: RunContext):
        img = ctx.snapshot()
        if img is None:
            return None
        blocks = _ocr_blocks(img, ctx.detector.ocr)
        hit = _find_text(blocks, text, exact=exact)
        return tuple(hit) if hit else None
    _find_full.step_label = f"find_text_on_window({text!r})"
    return _find_full


def press_key(key: str) -> Callable[[RunContext], bool]:
    def _press(ctx: RunContext):
        ok = ctx.actions.press(key)
        if ok:
            ctx.invalidate()
        return ok
    _press.step_label = f"press_key({key})"
    return _press


def paste_text(point: Tuple[float, float], text: str) -> Callable[[RunContext], bool]:
    """点输入区（窗口比例点）+ 粘贴文本，并用 OCR 验证消息真的进了输入框。

    剪贴板验证没有意义（刚写进去的内容必然还在），真正的证据是
    输入区里能 OCR 到消息文本。验证失败只记警告，不直接判失败 ——
    后续「发送」找不到按钮时自然会暴露问题。
    """
    def _paste(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        ix = int(point[0] * rect[2])
        iy = int(point[1] * rect[3])
        ok = ctx.actions.paste_text(ix, iy, text)
        if not ok:
            return False
        ctx.invalidate()
        head = (text or '').strip()[:8]
        if head:
            deadline = time.time() + 2.5
            while time.time() < deadline:
                img = ctx.snapshot()
                if img is not None:
                    blocks = _ocr_blocks(_roi_crop(img, ROI_CHAT_INPUT),
                                          ctx.detector.ocr)
                    joined = ' '.join(t for t, _ in blocks)
                    if head in joined:
                        ctx.invalidate()
                        return True
                time.sleep(0.4)
                ctx.invalidate()
            logger.warning("粘贴后未在输入区 OCR 到消息文本")
        return True
    _paste.step_label = f"paste_text({len(text)}字)"
    return _paste


def scroll_at(roi, amount: int) -> Callable[[RunContext], bool]:
    """在 ROI 中心滚动。"""
    def _scroll(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        cx = int((roi[0] + roi[2] / 2) * rect[2])
        cy = int((roi[1] + roi[3] / 2) * rect[3])
        ok = ctx.actions.scroll(cx, cy, amount)
        if ok:
            ctx.invalidate()
        return ok
    _scroll.step_label = f"scroll_at({amount})"
    return _scroll


def scroll_list_top(roi) -> Callable[[RunContext], bool]:
    """滚回列表顶部。"""
    def _top(ctx: RunContext):
        rect = ctx.capture.rect
        if not rect:
            return False
        cx = int((roi[0] + roi[2] / 2) * rect[2])
        cy = int((roi[1] + roi[3] / 2) * rect[3])
        ok = ctx.actions.scroll_list_top(cx, cy)
        if ok:
            ctx.invalidate()
        return ok
    _top.step_label = "scroll_list_top"
    return _top


# ---- 辅助 ───

def _take_anchor(ctx: RunContext, key: str) -> Optional[Tuple[int, int]]:
    _state, anchors = ctx.detect_current()
    if not anchors:
        return None
    pt = anchors.get(key)
    return tuple(pt) if pt else None


def wait(seconds: float) -> Callable[[RunContext], bool]:
    """等待（尽量少用；页面切换的等待优先用 poll_until(ensure_state(...))）。

    wait 也负责让截图缓存过期——等完的画面必然是新的。
    """
    def _wait(ctx: RunContext):
        time.sleep(seconds)
        ctx.invalidate()
        return True
    _wait.step_label = f"wait({seconds}s)"
    return _wait
