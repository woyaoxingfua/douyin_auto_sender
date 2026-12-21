# -*- coding: utf-8 -*-
"""仪表盘页：今日统计 / 抖音窗口状态 / 立即执行 / 停止 / 探针。"""
import logging
from datetime import datetime

import dearpygui.dearpygui as dpg

from core.window_capture import find_douyin_hwnd, get_window_rect, \
    is_window_ready, _get_window_title
from services.send_log import get_today_stats, get_recent_records
from services.process_stats import get_process_stats
from ui.theme import C_AMBER, C_GREEN, C_RED, C_TEXT_DIM
from ui.widgets import TagStore, show_toast, split_width, page_header
from ui.fonts import bind_to_item

logger = logging.getLogger(__name__)


class DashboardPage:
    """需要注入：run_task() / stop_task() / is_task_running() / primary_button_theme。"""

    def __init__(self, tags: TagStore, run_task, stop_task, is_task_running,
                 primary_button_theme=None):
        self.tags = tags
        self.run_task = run_task
        self.stop_task = stop_task
        self.is_task_running = is_task_running
        self.primary_button_theme = primary_button_theme

    def build(self):
        page_header("仪表盘", "今日概览与任务控制")

        card_w = split_width(3)
        with dpg.group(horizontal=True):
            with dpg.child_window(width=card_w, height=172, border=True,
                                   tag='card_today'):
                dpg.add_text("今日已发送", color=C_TEXT_DIM)
                self.tags.set('big_today', dpg.add_text("0", color=C_AMBER))
                bind_to_item(self.tags.get('big_today'), 38)
                dpg.add_text("条", color=C_TEXT_DIM)
                self.tags.set('dash_today_detail',
                              dpg.add_text("成功 0  ·  失败 0", color=C_TEXT_DIM))

            with dpg.child_window(width=card_w, height=172, border=True,
                                   tag='card_douyin'):
                dpg.add_text("抖音窗口", color=C_TEXT_DIM)
                self.tags.set('big_douyin', dpg.add_text("未检测", color=C_TEXT_DIM))
                bind_to_item(self.tags.get('big_douyin'), 24)
                self.tags.set('dash_douyin_detail',
                              dpg.add_text("—", color=C_TEXT_DIM, wrap=0))

            with dpg.child_window(width=card_w, height=172, border=True,
                                   tag='card_task'):
                dpg.add_text("任务状态", color=C_TEXT_DIM)
                self.tags.set('big_task', dpg.add_text("就绪", color=C_GREEN))
                bind_to_item(self.tags.get('big_task'), 24)
                self.tags.set('dash_task_detail',
                              dpg.add_text("—", color=C_TEXT_DIM, wrap=0))

        dpg.add_spacer(height=18)
        with dpg.group(horizontal=True):
            run_btn = dpg.add_button(label="立即执行任务", width=160, height=38,
                                     callback=self._on_run)
            if self.primary_button_theme:
                dpg.bind_item_theme(run_btn, self.primary_button_theme)
            dpg.add_button(label="停止", width=100, height=38,
                           callback=self._on_stop)
            dpg.add_button(label="零动作探针", width=130, height=38,
                           callback=self._on_probe)
            dpg.add_button(label="挪到副屏", width=120, height=38,
                           callback=self._on_secondary)

        dpg.add_spacer(height=18)
        with dpg.child_window(width=-1, height=-1, border=True, tag='card_recent'):
            dpg.add_text("最近发送", color=C_TEXT_DIM)
            self.tags.set('dash_recent',
                          dpg.add_text("暂无记录", color=C_TEXT_DIM, wrap=0))

    # ─── 回调 ───

    def _on_run(self, sender=None, app_data=None):
        if self.is_task_running():
            show_toast("任务正在运行中")
            return
        self.run_task()

    def _on_stop(self, sender=None, app_data=None):
        self.stop_task()

    def _on_probe(self, sender=None, app_data=None):
        """子进程跑零动作探针，结果写 run.log（不在 GUI 进程里碰 ctypes 截图细节）。"""
        import subprocess
        import sys
        from core.config import project_path
        show_toast("探针已启动，看监控页日志 / last_probe.png")
        subprocess.Popen([sys.executable, "-m", "tools.capture_probe"],
                         cwd=project_path("."))

    def _on_secondary(self, sender=None, app_data=None):
        from core.window_capture import move_window_to_secondary_screen
        hwnd = find_douyin_hwnd()
        if hwnd and move_window_to_secondary_screen(hwnd):
            show_toast("已挪到副屏")
        else:
            show_toast("未找到抖音窗口 / 无副屏")

    # ─── 刷新（后台线程调用，调用方负责加锁） ───

    def collect_state(self):
        """采集外部状态。

        必须放在 DPG 锁**之外**调用：find_douyin_hwnd() 会跨进程读窗口
        标题，遇到无响应的进程会阻塞；而刷新时正持有 DPG 全局 mutex，
        一旦阻塞，主线程渲染拿不到锁，整个窗口就变成"未响应"。
        """
        state = {'hwnd': None, 'title': '', 'rect': None, 'ready': False,
                 'stats': {'total': 0, 'success': 0, 'failed': 0},
                 'records': [], 'mem': None}
        try:
            state['hwnd'] = find_douyin_hwnd()
        except Exception:
            pass
        if state['hwnd']:
            try:
                state['title'] = _get_window_title(state['hwnd'])
                state['rect'] = get_window_rect(state['hwnd'])
                state['ready'] = is_window_ready(state['hwnd'])
            except Exception:
                pass
        try:
            state['stats'] = get_today_stats()
        except Exception:
            pass
        try:
            state['records'] = get_recent_records(limit=8)
        except Exception:
            pass
        try:
            state['mem'] = get_process_stats()['total_memory_mb']
        except Exception:
            pass
        return state

    def refresh(self, state=None):
        """把 collect_state() 采到的数据刷到界面上（只在锁内调用）。"""
        if state is None:
            state = self.collect_state()
        stats = state['stats']
        if self.tags.exists('big_today'):
            dpg.set_value(self.tags.get('big_today'), str(stats['success']))
            dpg.set_value(self.tags.get('dash_today_detail'),
                          f"成功 {stats['success']}  ·  失败 {stats['failed']}  ·  共 {stats['total']}")

        # 卡片宽度随窗口自适应（窗口大小变了要跟上）
        card_w = split_width(3, use_actual=True)
        for tag in ('card_today', 'card_douyin', 'card_task'):
            if self.tags.exists(tag):
                dpg.configure_item(self.tags.get(tag), width=card_w)

        if self.tags.exists('dash_recent'):
            records = state['records']
            if records:
                lines = []
                for r in reversed(records):
                    ts = (r.get('ts') or '')[:19]
                    mark = "√" if r.get('success') else "×"
                    preview = (r.get('message_preview', '') or '')[:48].replace('\n', ' ')
                    lines.append(f"{ts}  {mark}  {r.get('friend', '')}  "
                                 f"{r.get('duration_ms', 0)}ms  {preview}")
                dpg.set_value(self.tags.get('dash_recent'), '\n'.join(lines))
            else:
                dpg.set_value(self.tags.get('dash_recent'), "暂无记录")

        hwnd = state['hwnd']
        if hwnd:
            rect = state['rect'] or (0, 0, 0, 0)
            title = state['title']
            ready = state['ready']
            dpg.set_value(self.tags.get('big_douyin'),
                          "已绑定" if ready else "已最小化")
            dpg.configure_item(self.tags.get('big_douyin'),
                               color=C_GREEN if ready else C_RED)
            dpg.set_value(self.tags.get('dash_douyin_detail'),
                          f"{title[:20]} @({rect[0]},{rect[1]}) {rect[2]}x{rect[3]}")
        else:
            dpg.set_value(self.tags.get('big_douyin'), "未检测")
            dpg.configure_item(self.tags.get('big_douyin'), color=C_TEXT_DIM)
            dpg.set_value(self.tags.get('dash_douyin_detail'), "—")

        # 顶部状态栏同步（原来只有 build 时写死的占位符，从不刷新）
        if self.tags.exists('header_douyin'):
            dpg.set_value(self.tags.get('header_douyin'),
                          "抖音 已绑定" if hwnd else "抖音 未检测")
        if self.tags.exists('header_proc'):
            mem = state['mem']
            dpg.set_value(self.tags.get('header_proc'),
                          f"内存 {mem:.0f} MB" if mem is not None else "内存 —")

        running = self.is_task_running()
        dpg.set_value(self.tags.get('big_task'), "运行中" if running else "就绪")
        dpg.configure_item(self.tags.get('big_task'),
                           color=C_AMBER if running else C_GREEN)
        now = datetime.now().strftime('%H:%M:%S')
        dpg.set_value(self.tags.get('dash_task_detail'),
                      f"{'任务执行中' if running else '空闲'} · 刷新 {now}")
