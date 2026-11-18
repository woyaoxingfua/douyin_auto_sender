# -*- coding: utf-8 -*-
"""v7.1 自动化流程：原子步骤组合（用法直观到像写菜谱）。

整个"给一个好友发消息"的流程 = 一份步骤清单，每行一个意图：

    seq(
        ensure_window(),                       # 绑定抖音窗口
        any_of(                                # 进消息列表：
            ensure_state(MESSAGE_LIST),        #   已在列表页 -> 直接过
            seq(ensure_state(HOME),            #   或：从首页点消息入口
                click(anchor_key='sixin_entry')),
        ),
        find_friend(name),                     # 滚动查找好友并点开聊天
        poll_until(ensure_state(CHAT_OPEN), timeout=6),   # 确认真的进聊天了
        paste_text(INPUT_POINT, message),      # 粘贴消息
        recover(                               # 发送（失败则 Esc 收尾）：
            any_of(click_text('发送', roi=SEND_ROI), press_key('enter')),
            via=press_key('esc'),
        ),
        optional(seq(ensure_state(CHAT_OPEN),  # 退出聊天（已在列表页则跳过）
                     click(anchor_key='chat_exit'))),
    )

入口：
  python -m core.bot --friend 王佳豪    # 单好友
  python -m core.bot --now             # 全量
  python -m core.bot --probe           # 零动作探针
"""
import argparse
import logging
import time
from typing import Callable, Dict, Optional

from core.page_state import HOME, MESSAGE_LIST, CHAT_OPEN
from core.steps import (RunContext, StepOutcome, prepare, run, seq, any_of,
                         recover, poll_until, repeat_until, optional, wait,
                         ensure_state, anchor, find_text_in_roi, click,
                         click_text, press_key, paste_text, scroll_at,
                         scroll_list_top, snap, detect, StopRequested)
from core.window_capture import move_window_to_secondary_screen
from services.send_log import log_send

logger = logging.getLogger(__name__)

# 窗口相对 ROI / 比例点（与 v7 相同的实测校准值）
FRIEND_LIST_ROI = (0.63, 0.05, 0.35, 0.93)   # 消息页右侧会话列表
SEND_ROI = (0.60, 0.80, 0.38, 0.18)           # 聊天窗底部发送区
INPUT_POINT = (0.72, 0.88)                    # 聊天输入区（窗口比例点）


# ─── 窗口绑定原子（补在 steps 之上，属于业务层） ───

def ensure_window(timeout: float = 10.0) -> Callable:
    """绑定抖音窗口三件套（capture/detector/actions 注入 ctx）。"""
    def _ensure(ctx: RunContext):
        # ctx 由 run_flow 创建时已绑定窗口；这里校验窗口仍然有效
        if not ctx.capture.is_ready():
            return None
        return True
    _ensure.step_label = "ensure_window"
    return _ensure


# ─── 复合业务步骤（也是普通步骤，可再被组合） ───

def enter_message_list() -> Callable:
    """进入消息列表页：已在则直接过；在首页则点消息入口。"""
    return any_of(
        ensure_state(MESSAGE_LIST, "已在消息列表"),
        seq(ensure_state(HOME, "从首页进入"),
            click(anchor_key='sixin_entry')),
        label="enter_message_list",
    )


def find_friend(name: str, max_rounds: int = 12) -> Callable:
    """在消息列表里找到好友并点开聊天。

    repeat_until 语义：每轮 = 截图 + 列表 ROI 找名字；找到即点击并返回坐标；
    找不到 = 向下滚一屏进入下一轮；超过 max_rounds 判失败。
    """
    def _one_round(ctx: RunContext):
        img = ctx.snapshot()   # 走缓存：同一画面多原子不重复截图
        if img is None:
            return None
        from core.page_state import _roi_crop, _ocr_blocks, _find_text
        W, H = img.size
        sub = _roi_crop(img, FRIEND_LIST_ROI)
        blocks = _ocr_blocks(sub, ctx.detector.ocr)
        hit = _find_text(blocks, name)
        if hit:
            win_pt = (int(FRIEND_LIST_ROI[0] * W + hit[0]),
                      int(FRIEND_LIST_ROI[1] * H + hit[1]))
            ctx.actions.click(win_pt[0], win_pt[1])
            ctx.invalidate()   # 点开聊天 -> 画面变了
            return win_pt
        # 本轮没找到：向下滚一屏，下一轮重找（滚动也改变画面）
        rect = ctx.capture.rect
        cx = int((FRIEND_LIST_ROI[0] + FRIEND_LIST_ROI[2] / 2) * rect[2])
        cy = int((FRIEND_LIST_ROI[1] + FRIEND_LIST_ROI[3] / 2) * rect[3])
        ctx.actions.scroll(cx, cy, -5)
        ctx.invalidate()
        return None

    _one_round.step_label = f"find_friend_round({name})"
    return repeat_until(_one_round,
                        lambda ctx, ret: bool(ret),
                        max_rounds=max_rounds,
                        label=f"find_friend({name})")


def send_message(message: str) -> Callable:
    """粘贴 + 发送（发送失败按 Esc 收尾，不留悬空会话）。"""
    return seq(
        paste_text(INPUT_POINT, message),
        recover(
            any_of(click_text("发送", roi=SEND_ROI), press_key("enter")),
            via=press_key("esc"),
            label="send_with_fallback",
        ),
        label="send_message",
    )


def exit_chat() -> Callable:
    """退出聊天：点退出按钮；已在列表页（聊天自动关了）不算失败。"""
    return optional(
        seq(ensure_state(CHAT_OPEN, "退出前确认还在聊天页"),
            click(anchor_key='chat_exit')),
        label="exit_chat",
    )


def flow_send_to_friend(name: str, message: str) -> Callable:
    """完整流程：进列表 -> 找好友 -> 粘贴发送 -> 退出。"""
    return seq(
        ensure_window(),
        enter_message_list(),
        find_friend(name),
        poll_until(ensure_state(CHAT_OPEN, "点开好友后应进入聊天"), timeout=6),
        send_message(message),
        optional(poll_until(ensure_state(MESSAGE_LIST, "发送后回列表"), timeout=4)),
        exit_chat(),
        label=f"send_to({name})",
    )


# ─── 流程运行 ───

def run_flow(flow: Callable, ctx: RunContext) -> StepOutcome:
    """执行流程并输出步骤账本。"""
    outcome = run(flow, ctx)
    for entry in outcome.steps:
        mark = "✓" if entry.get("ok") else "✗"
        logger.info(f"  {mark} {entry.get('step')} ({entry.get('ms')}ms)")
    if outcome.error == "stopped":
        logger.info("⏹ 流程被用户停止")
    elif not outcome.ok:
        logger.error(f"流程失败: {outcome.error}")
    return outcome


def send_to_friend(ctx: RunContext, friend: Dict, message: str) -> Dict:
    """单个好友的完整发送 + 留痕。"""
    name = friend.get('nickname', '?')
    start = time.time()
    outcome = run_flow(flow_send_to_friend(name, message), ctx)
    duration_ms = int((time.time() - start) * 1000)
    result = {
        "friend": name,
        "success": outcome.ok,
        "stopped": outcome.error == "stopped",
        "steps": outcome.steps,
        "duration_ms": duration_ms,
    }
    log_send(friend=name, success=outcome.ok, method="v7.1-steps",
             message=message, duration_ms=duration_ms)
    logger.info(f"{'✅' if outcome.ok else '❌'} {name} ({duration_ms}ms)")
    return result


def build_message(friend: Dict) -> Optional[str]:
    """生成消息文本：激活预设；天气预设走 services.weather。"""
    from services.messages import MessageManager
    from core.config import config_store
    from services.weather import get_weather_data

    mgr = MessageManager()
    preset = mgr.get_active_preset()
    if not preset:
        return None
    if preset.get('use_weather_api'):
        cfg = config_store.get()
        try:
            return get_weather_data(
                friend.get('city_name', ''), friend.get('nickname', ''),
                cfg.get('api_key', ''), cfg.get('api_host', ''),
                friend.get('location_id', ''), preset.get('template'))
        except Exception as e:
            logger.error(f"天气接口失败: {e}")
            return None
    return mgr.format_message(preset['id'], {"nickname": friend.get('nickname', '')})


def probe(ctx: RunContext):
    """零动作探针：截图 + 状态识别。"""
    from core.config import project_path
    outcome = run(detect(), ctx)
    img_outcome = run(snap(), ctx)
    print(f"截图模式: {ctx.capture._last_mode}, "
          f"尺寸: {img_outcome.result.size if img_outcome.result else None}")
    print(f"识别状态: {ctx.data.get('last_state', '—')}, detect 返回: {outcome.result}")
    if img_outcome.result is not None:
        out = project_path('last_probe.png')
        img_outcome.result.save(out)
        print(f"已保存 {out}")


def main():
    parser = argparse.ArgumentParser(description="v7.1 原子步骤版抖音助手")
    parser.add_argument('--friend', type=str, help='指定单个好友昵称')
    parser.add_argument('--now', action='store_true', help='处理配置里全部好友')
    parser.add_argument('--probe', action='store_true', help='零动作探针')
    parser.add_argument('--to-secondary', action='store_true',
                        help='启动时把抖音窗口挪到副屏')
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s - %(levelname)s - %(message)s')

    from core.config import config_store

    try:
        ctx = prepare()
    except Exception as e:
        logging.error(f"❌ {e}，请先打开抖音 PC 客户端（窗口可见）")
        return

    if args.to_secondary:
        move_window_to_secondary_screen(ctx.capture.hwnd)
        time.sleep(0.5)

    if args.probe:
        probe(ctx)
        return

    friends = config_store.get_friends()
    if args.friend:
        friends = [f for f in friends if f.get('nickname') == args.friend]
        if not friends:
            logging.error(f"❌ 配置中找不到好友: {args.friend}")
            return
    if not friends:
        logging.error("❌ 好友列表为空")
        return

    logging.info(f"待发送好友: {len(friends)} 人, 截图模式: {ctx.capture.capture_mode}")
    logging.info("⏳ 3 秒后开始（请勿移动鼠标，甩到左上角可紧急停止）...")
    time.sleep(3)

    results = []
    for friend in friends:
        message = build_message(friend)
        if not message:
            logging.warning(f"跳过 {friend.get('nickname')}: 消息生成为空")
            continue
        try:
            results.append(send_to_friend(ctx, friend, message))
        except StopRequested:
            logging.info("⏹ 收到停止请求，结束本次任务")
            break
        if results and results[-1].get("stopped"):
            break

    ok = sum(1 for r in results if r["success"])
    logging.info(f"🎉 完成: 成功 {ok}/{len(results)}")
    for r in results:
        logging.info(f"  {'✓' if r['success'] else '✗'} {r['friend']} ({r['duration_ms']}ms)")


if __name__ == "__main__":
    main()
