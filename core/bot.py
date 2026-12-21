# -*- coding: utf-8 -*-
"""v7.1 自动化流程：**原子组合**（流程即代码）。

这个文件只做一件事：把 core/atoms.py 里的业务原子拼成流程。
识别细节（找哪个字、匹配哪张图、点在哪个比例坐标）全部下沉到原子内部，
并由 config.json 的 targets 段配置 —— 抖音改版时改配置，不改这里。

给一个好友发消息 = 一串原子：

    seq(
        goto_message_list(),           # 进消息列表（未知页面自动 ESC 退回）
        open_conversation(name),       # 在会话列表里找好友并点开
        poll_until(ensure_state(CHAT_OPEN)),   # 确认私信面板真的展开了
        paste_message(message),        # 点输入框 + 粘贴
        press_send(),                  # 点发送（回车兜底）
        verify_input_cleared(message), # 校验输入框清空 = 真的发出去了
        close_conversation(),          # 关闭面板（点 × 或 ESC）
    )

想改成「先搜索好友再发」、或者「发完不关面板」，改这里的组合即可，
原子本身不用动。

入口：
  python -m core.bot --friend 王佳豪    # 单好友
  python -m core.bot --now             # 全量
  python -m core.bot --probe           # 零动作探针
"""
import argparse
import logging
import time
from typing import Callable, Dict, Optional

from core.atoms import (any_friend_visible, click_at, click_last,
                        click_panel_back, click_panel_close, click_target,
                        click_target_and_wait, escape_back, find_avatar,
                        find_target, find_template, find_text, focus_window,
                        input_cleared, is_not_state, is_state, paste_at,
                        press_key, probe_head, probe_text_visible, scroll_by,
                        scroll_to_top, target_exists, target_roi, target_spec,
                        wait)
from core.page_state import (CHAT_OPEN, HOME, MESSAGE_LIST, ROI_CHAT_INPUT,
                             ROI_CONV_LIST)
from core.steps import (RunContext, StepOutcome, StepError, prepare, run, seq,
                         any_of, recover, poll_until, repeat_until, optional,
                         wait as wait_step, ensure_state, anchor,
                         find_text_in_roi, click, click_text, paste_text,
                         scroll_at, scroll_list_top, snap, detect,
                         StopRequested)
from core.window_capture import move_window_to_secondary_screen
from services.send_log import log_send

logger = logging.getLogger(__name__)

# 会话列表区（右侧面板的条目区）——找好友只在这里找
FRIEND_LIST_ROI = target_roi('friend_list', ROI_CONV_LIST)
SEND_ROI = target_roi('send_button', (0.60, 0.80, 0.38, 0.18))
INPUT_POINT = (0.72, 0.88)   # 聊天输入区（窗口比例点）

# 面板返回箭头（会话态 -> 会话列表态）：在面板标题行最左侧
PANEL_BACK_POINT = (0.759, 0.105)


# ─── 窗口绑定原子（补在 steps 之上，属于业务层） ───

def ensure_window(timeout: float = 10.0) -> Callable:
    """原子：校验抖音窗口仍然有效。"""
    def _ensure(ctx: RunContext):
        if not ctx.capture.is_ready():
            return None
        return True
    _ensure.step_label = "ensure_window"
    return _ensure


# ══════════════════════════════════════════════════════════════════════
#  流程 = 最小原子的排列组合
#
#  下面每个 flow_* 都是一段「原子的排列组合」，不含任何逻辑分支：
#  所有判断都写在 any_of / seq / repeat_until 的结构里，失败与降级
#  路径一眼可见。组合器（seq / any_of / repeat_until / optional / until）
#  让同一批原子能拼出不同的流程 —— 想改成"先搜索好友再发"，
#  换一个组合即可，原子本身不动。
# ══════════════════════════════════════════════════════════════════════

def flow_enter_message_list() -> Callable:
    """组合：进会话列表页（**点完必须验证**）。

    真机实测的三个关键事实（2026-12-21）：

    1. 顶栏「消息」是 **toggle**：面板开着时点它会**关掉**面板，
       关着时点它才展开。所以"点一下就往下走"必然错一半。
    2. 右侧面板有两级：会话列表 -> 点某个会话 -> 聊天。
       聊天态按 ESC **关不掉**（实测无效），必须点面板标题行左侧的
       返回箭头 ‹ 才会退回列表。
    3. 面板标题「消息 (99+)」+ 搜索框，是会话列表态的可靠特征；
       底部「发送消息」输入框是聊天态的可靠特征。

    所以这里的每一步都带状态验证，验证不过就换一条路，
    绝不带着"没进列表"的假设继续往下找好友（那正是"胡乱翻动"的来源）。
    """
    return any_of(
        # 已经在列表页
        seq(is_state(MESSAGE_LIST), label="已在会话列表"),

        # 会话态：点面板返回箭头退回列表（ESC 对会话态无效）
        seq(is_state(CHAT_OPEN),
            click_panel_back(),
            label="会话退回列表"),

        # 其它状态：点顶栏消息入口，并确认真的展开了列表
        seq(is_not_state(CHAT_OPEN),
            click_target_and_wait('message_entry', {MESSAGE_LIST},
                                  timeout=8.0, settle=1.0),
            label="点消息入口进列表"),

        label="enter_message_list",
    )


def flow_open_conversation(name: str, avatar_text: str = "",
                           avatar_image: str = "",
                           max_rounds: int = 12) -> Callable:
    """组合：在**会话列表**里找到好友并点开。

    识别方式任选其一（命中任一即算找到）：
      OCR 文字    : 好友的识别文字 avatar_text（为空则用昵称 name）
      头像模板图  : avatar_image 指定的会话条目模板图

    搜索范围严格限定在右侧面板的会话条目区（ROI_CONV_LIST）。
    开太宽会把个人主页上的好友昵称也扫进来 —— 点那个等于点主页上的
    名字，点了不会打开会话，于是流程只能一直往下滚（"胡乱翻动"）。

    每轮：先找名字 -> 找到了就点；没找到就往下滚一屏。
    往下滚完还没找到 -> 滚回列表顶部再来一轮。
    """
    def _round():
        branches = []
        for text in (avatar_text, name):
            if text:
                branches.append(
                    seq(find_text(text, roi=FRIEND_LIST_ROI, out_key='_hit'),
                        click_last()))
        if avatar_image:
            # 头像模板图兜底：昵称被备注覆盖 / OCR 认不出时用
            branches.append(
                seq(find_avatar(avatar_image, roi=FRIEND_LIST_ROI,
                                out_key='_hit'),
                    click_last()))
        branches.append(scroll_by(-5, roi=FRIEND_LIST_ROI))
        return any_of(*branches, label="friend_round")

    def _found(ctx, ret):
        # 找到的标志由 find_text / find_avatar 的 out_key 写入
        return bool(ctx.data.get('_hit'))

    return any_of(
        repeat_until(_round(), condition=_found, max_rounds=max_rounds),
        seq(scroll_to_top(FRIEND_LIST_ROI), wait(0.8),
            repeat_until(_round(), condition=_found, max_rounds=max_rounds)),
        label=f"open_conversation({name})",
    )


def flow_paste_and_send(message: str) -> Callable:
    """组合：粘贴消息 + 点发送。

    发送按钮用配置里的降级链定位（文字「发送」-> 模板图 -> 坐标）；
    找不到就按回车。

    粘贴后显式校验"消息真的进了输入框" —— 粘贴失败时占位提示不会消失，
    也就不会出现发送按钮，不校验的话会一路错到点发送那步才暴露。
    """
    return seq(
        wait(1.5),                 # 等私信面板加载出来
        paste_at(message, point=INPUT_POINT),
        optional(poll_until(
            probe_text_visible(probe_head(message), roi=ROI_CHAT_INPUT),
            timeout=3)),
        any_of(
            click_target('send_button'),
            press_key('enter'),
            label="send",
        ),
        label="paste_and_send",
    )


def flow_close_conversation() -> Callable:
    """组合：关掉私信面板。

    面板有两级，退法不同（真机实测）：
      会话态   -> 点标题行的返回箭头 ‹ 退回会话列表
      列表态   -> 点标题行右端的 × 关掉整个面板
    ESC 对会话态**无效**，所以不能把它当主路径。
    """
    return any_of(
        # 会话态：退回列表
        seq(is_state(CHAT_OPEN), click_panel_back(), wait(0.8)),
        # 列表态：关掉面板
        seq(is_state(MESSAGE_LIST), click_panel_close(), wait(0.8)),
        # 兜底
        seq(click_panel_close(), wait(0.8)),
        label="close_conversation",
    )


def flow_send_to_friend(name: str, message: str, avatar_text: str = "",
                        avatar_image: str = "") -> Callable:
    """组合：给一个好友发一条消息（完整流程）。"""
    return seq(
        ensure_window(),

        # ① 私信面板开着的话先退到会话列表 ——
        #    否则"找好友"会在错误的层级里找（会话面板里也有好友昵称，
        #    找到的是标题栏，点它等于没点）。
        optional(seq(is_state(CHAT_OPEN), click_panel_back(), wait(1.0))),

        # ② 进会话列表页（每一步都带状态验证）
        flow_enter_message_list(),

        # ③ 在会话列表里找到这个好友并点开（OCR 文字 / 头像模板图）
        flow_open_conversation(name, avatar_text=avatar_text,
                               avatar_image=avatar_image),

        # ④ 粘贴 + 发送
        # 这里**不**等 CHAT_OPEN 状态：那个判定靠「退出会话」/「发送消息」
        # 占位提示，抖音 PC 私信面板的文字不稳定，判不出来就卡死。
        # 点开好友后直接粘贴 —— 粘贴不上会自然失败，不会误发。
        flow_paste_and_send(message),

        # ⑥ 校验输入框已清空（= 消息确实发出去了）；不确认不算失败，
        #    但结论会写进发送记录
        optional(poll_until(input_cleared(message), timeout=3)),

        # ⑦ 收尾：关掉面板（会话态退回列表，列表态关面板）
        optional(flow_close_conversation()),
        label=f"send_to({name})",
    )


def flow_probe() -> Callable:
    """组合：零动作探针（只截图 + 识别状态）。"""
    return seq(
        ensure_window(),
        detect(),
        label="probe",
    )


# ─── 兼容层：旧函数名 -> 新组合 ───

def enter_message_list() -> Callable:
    """进入消息列表页。"""
    return flow_enter_message_list()


def find_friend(name: str, max_rounds: int = 12) -> Callable:
    """在会话列表里找到好友并点开。"""
    return flow_open_conversation(name, max_rounds=max_rounds)


def send_message(message: str) -> Callable:
    """粘贴 + 发送。"""
    return flow_paste_and_send(message)


def verify_sent(message: str) -> Callable:
    """校验消息确实发出去了。"""
    return input_cleared(message)


def exit_chat() -> Callable:
    """关闭私信面板。"""
    return flow_close_conversation()


# ─── 流程运行 ───

def run_flow(flow: Callable, ctx: RunContext) -> StepOutcome:
    """执行流程并输出步骤账本。"""
    outcome = run(flow, ctx)
    for entry in outcome.steps:
        mark = "√" if entry.get("ok") else "×"
        logger.info(f"  {mark} {entry.get('step')} ({entry.get('ms')}ms)")
    if outcome.error == "stopped":
        logger.info("[STOP] 流程被用户停止")
    elif not outcome.ok:
        logger.error(f"流程失败: {outcome.error}")
    return outcome


def send_to_friend(ctx: RunContext, friend: Dict, message: str) -> Dict:
    """单个好友的完整发送 + 留痕。"""
    name = friend.get('nickname', '?')
    start = time.time()
    outcome = run_flow(
        flow_send_to_friend(name, message,
                            friend.get('avatar_text', ''),
                            friend.get('avatar_image', '')),
        ctx)
    duration_ms = int((time.time() - start) * 1000)
    # 发送是否得到确认（输入框清空 = 真的发出去了）。
    # 老实现没有这一项，"点了发送按钮"就被当成发送成功。
    verified = bool(ctx.data.get('sent_verified'))
    result = {
        "friend": name,
        "success": outcome.ok,
        "verified": verified,
        "stopped": outcome.error == "stopped",
        "steps": outcome.steps,
        "duration_ms": duration_ms,
    }
    log_send(friend=name, success=outcome.ok and verified,
             method="v7.1-atoms",
             message=message, duration_ms=duration_ms)
    logger.info(f"{'[OK]' if outcome.ok else '[FAIL]'} {name} "
                f"({duration_ms}ms, 已确认发送={verified})")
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
        logging.error(f"[FAIL] {e}，请先打开抖音 PC 客户端（窗口可见）")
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
            logging.error(f"[FAIL] 配置中找不到好友: {args.friend}")
            return
    if not friends:
        logging.error("[FAIL] 好友列表为空")
        return

    logging.info(f"待发送好友: {len(friends)} 人, 截图模式: {ctx.capture.capture_mode}")
    logging.info("[WAIT] 3 秒后开始（请勿移动鼠标，甩到左上角可紧急停止）...")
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
            logging.info("[STOP] 收到停止请求，结束本次任务")
            break
        if results and results[-1].get("stopped"):
            break

    ok = sum(1 for r in results if r["success"])
    verified = sum(1 for r in results if r.get("verified"))
    logging.info(f"[DONE] 完成: 成功 {ok}/{len(results)} (其中 {verified} 条确认送达)")
    for r in results:
        mark = "√" if r['success'] else "×"
        logging.info(f"  {mark} {r['friend']} ({r['duration_ms']}ms)")


if __name__ == "__main__":
    main()
