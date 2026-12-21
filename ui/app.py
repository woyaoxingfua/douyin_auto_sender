# -*- coding: utf-8 -*-
"""DearPyGui 应用薄壳（v7 重写：从 2238 行 dpg_app.py 瘦身为组装器）。

职责只剩三件事：
  1. 组装：主题 + 状态栏 + 六个 tab（页面类各自负责内容）
  2. 任务线程：run/stop 与 Mini 窗状态同步
  3. 后台循环：定时采样刷新（dashboard/monitor 交替，节流 2.5s）
"""
import ctypes
import logging
import threading
import time
from datetime import datetime

import dearpygui.dearpygui as dpg

from core.config import config_store, project_path
from services.process_stats import get_process_stats
from services.scheduler import Scheduler
from ui.fonts import setup_chinese_fonts
from ui.mini_window import MiniStatusWindow
from ui.pages.dashboard import DashboardPage
from ui.pages.friends import FriendsPage
from ui.pages.history import HistoryPage
from ui.pages.messages import MessagesPage
from ui.pages.monitor import MonitorPage
from ui.pages.settings import SettingsPage
from ui.theme import (build_themes, build_primary_button, to_hex,
                     C_AMBER, C_GREEN, C_TEXT_DIM, C_TEXT_MUTE)
from ui.widgets import TagStore, GuiLogHandler, dpg_locked, show_toast

logger = logging.getLogger(__name__)

WINDOW_TITLE = "Douyin Weather Assistant v7"


class App:
    def __init__(self, logger: logging.Logger, mini_window=None):
        self.logger = logger
        self.tags = TagStore()
        self.mini = mini_window
        self.themes = build_themes()
        self.primary_button_theme = build_primary_button()
        self.scheduler = Scheduler()
        self.scheduler.on_fire = self.run_task

        # 任务状态
        self.worker = None
        self._task_running = False
        self._stop_flag = threading.Event()
        self._current_friend = "-"
        self._dpg_hwnd = None
        self._running = True

        # 页面
        self.page_dashboard = DashboardPage(
            self.tags, run_task=self.run_task, stop_task=self.stop_task,
            is_task_running=lambda: self._task_running,
            primary_button_theme=self.primary_button_theme)
        self.page_friends = FriendsPage(self.tags)
        self.page_messages = MessagesPage(self.tags)
        self.page_monitor = MonitorPage(self.tags)
        self.page_history = HistoryPage(self.tags)
        self.page_settings = SettingsPage(
            self.tags, apply_theme=self.apply_theme, scheduler=self.scheduler)

    # ─── 组装 ───

    def build(self):
        self._apply_saved_theme()
        self._build_main_window()

        # 日志桥
        handler = GuiLogHandler(self.tags, self.mini)
        handler.setFormatter(logging.Formatter('%(message)s'))
        self.logger.addHandler(handler)

        # Mini 窗恢复回调
        if self.mini:
            self.mini.set_restore_callback(self.restore_from_mini)

        self._cache_hwnd()

        # 调度器
        try:
            cfg = config_store.get()
            self.scheduler.configure(cfg.get('scheduler_enabled', True),
                                     cfg.get('schedule_time', '08:00'))
        except Exception as e:
            self.logger.warning(f"调度配置异常: {e}")
        self.scheduler.start()

        self._start_background_loop()

    def _build_main_window(self):
        with dpg.window(label=WINDOW_TITLE, tag="primary") as primary:
            # 顶栏用两列表格实现左右分区：
            # DPG 没有 flex，horizontal group 里的 spacer(width=-1) 撑不开，
            # 只有表格能稳定地把右侧内容推到窗口右缘。
            with dpg.table(header_row=False, width=-1, height=34,
                           no_host_extendY=True,
                           policy=dpg.mvTable_SizingStretchProp):
                dpg.add_table_column(init_width_or_weight=0.35)
                dpg.add_table_column(init_width_or_weight=0.65)

                with dpg.table_row():
                    with dpg.group(horizontal=True):
                        dpg.add_text("抖音天气助手", color=C_AMBER)
                        dpg.add_spacer(width=8)
                        dpg.add_text("v7", color=C_TEXT_MUTE)

                    with dpg.group(horizontal=True):
                        self.tags.set('header_douyin',
                                      dpg.add_text("抖音 —", color=C_TEXT_DIM))
                        dpg.add_spacer(width=20)
                        self.tags.set('header_proc',
                                      dpg.add_text("内存 —", color=C_TEXT_DIM))
                        dpg.add_spacer(width=20)
                        self.tags.set('time_text', dpg.add_text("", color=C_TEXT_DIM))
                        dpg.add_spacer(width=-1)   # 把右侧按钮推到最右
                        dpg.add_button(label="最大化", width=76, height=26,
                                       callback=self.toggle_maximize)
                        dpg.add_button(label="小窗", width=64, height=26,
                                       callback=lambda s, a: self.enter_mini_mode())
                        dpg.add_button(label="停止任务", width=88, height=26,
                                       callback=lambda s, a: self.stop_task())

            dpg.add_separator()
            with dpg.tab_bar():
                with dpg.tab(label="仪表盘"):
                    self.page_dashboard.build()
                with dpg.tab(label="好友"):
                    self.page_friends.build()
                with dpg.tab(label="消息预设"):
                    self.page_messages.build()
                with dpg.tab(label="设置"):
                    self.page_settings.build()
                with dpg.tab(label="监控"):
                    self.page_monitor.build()
                with dpg.tab(label="发送记录"):
                    self.page_history.build()

        # 必须显式声明 primary window：DPG 不会自动把窗口撑满视口，
        # 不声明的话 ImGui 会按内容自适应宽度，界面只占窗口左上角一小块。
        dpg.set_primary_window(primary, True)

    def _apply_saved_theme(self):
        try:
            name = config_store.get().get('ui', {}).get('theme', '暗色')
            dpg.bind_theme(self.themes['light' if name == '亮色' else 'dark'])
        except Exception:
            dpg.bind_theme(self.themes['dark'])

    def apply_theme(self, name: str):
        dpg.bind_theme(self.themes['light' if name == '亮色' else 'dark'])

    def _cache_hwnd(self):
        """取主窗口句柄。

        build() 阶段 GLFW 还没创建原生窗口，按标题查找必然落空
        （旧实现因此永远拿不到句柄，"小窗/还原"按钮形同虚设）。
        这里只走 Win32，不碰非线程安全的 DPG API（本方法在后台线程里调用）。
        """
        try:
            from ctypes import wintypes
            u = ctypes.windll.user32
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
            def _cb(h, _):
                n = u.GetWindowTextLengthW(h)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(h, buf, n + 1)
                    if buf.value == WINDOW_TITLE:
                        found.append(h)
                        return False
                return True

            u.EnumWindows(_cb, 0)
            if found:
                self._dpg_hwnd = int(found[0])
                return self._dpg_hwnd
        except Exception:
            pass
        return None

    def toggle_maximize(self, sender=None, app_data=None):
        """最大化 / 还原主窗口。"""
        try:
            hwnd = self._cache_hwnd()
            if not hwnd:
                self.logger.warning("拿不到主窗口句柄，无法切换最大化")
                return
            u = ctypes.windll.user32
            if u.IsZoomed(hwnd):
                u.ShowWindow(hwnd, 9)      # SW_RESTORE
            else:
                u.ShowWindow(hwnd, 3)      # SW_MAXIMIZE
        except Exception as e:
            self.logger.error(f"切换最大化失败: {e}")

    # ─── 任务执行 ───

    def run_task(self, friend_name=None):
        """启动任务线程（friend_name 可选单好友）。"""
        # 同步置位：必须在起线程之前，否则连点会并发创建多个 worker
        if self._task_running:
            show_toast("任务正在运行中")
            return
        self._task_running = True
        self._stop_flag.clear()
        self._enter_mini_safely()
        self.worker = threading.Thread(
            target=self._task_thread, args=(friend_name,), daemon=True)
        self.worker.start()

    def stop_task(self):
        if self._task_running:
            self._stop_flag.set()
            self.logger.info("[STOP] 已请求停止任务")
            show_toast("已请求停止任务")
        else:
            show_toast("没有正在运行的任务")

    def _task_thread(self, friend_name=None):
        self._update_mini()
        try:
            self.logger.info("开始执行自动化任务 (v7.1 步骤流水线)")
            from core.bot import build_message, send_to_friend
            from core.steps import prepare, StopRequested

            friends = config_store.get_friends()
            if friend_name:
                friends = [f for f in friends if f.get('nickname') == friend_name]
            if not friends:
                self.logger.error("好友列表为空（或指定好友不存在）")
                return

            try:
                ctx = prepare(timeout=10, stop_check=self._stop_flag.is_set)
            except Exception as e:
                self.logger.error(f"绑定抖音窗口失败: {e}")
                return
            self.logger.info(f"已绑定抖音窗口, 截图模式: {ctx.capture.capture_mode}")

            ok = 0
            for friend in friends:
                if self._stop_flag.is_set():
                    self.logger.info("任务已被用户停止")
                    break
                self._current_friend = friend.get('nickname', '?')
                self._update_mini()
                message = build_message(friend)
                if not message:
                    self.logger.warning(f"跳过 {self._current_friend}: 消息生成为空")
                    continue
                try:
                    result = send_to_friend(ctx, friend, message)
                except StopRequested:
                    self.logger.info("收到停止请求，结束本次任务")
                    break
                if result.get('success'):
                    ok += 1
                if result.get('stopped'):
                    break
            self.logger.info(f"任务完成: 成功 {ok}/{len(friends)}")
        except Exception as e:
            self.logger.error(f"任务失败: {e}", exc_info=True)
        finally:
            self._task_running = False
            self._current_friend = "-"
            self._update_mini()
            self._refresh_history_safe()

    # ─── Mini 窗 ───

    def _enter_mini_safely(self):
        if not self.mini:
            return
        try:
            self.mini.show()
        except Exception as e:
            self.logger.debug(f"Mini 窗显示失败: {e}")

    def enter_mini_mode(self):
        """进入小窗模式：显示 Mini 悬浮窗 + 主窗口最小化。"""
        self._enter_mini_safely()
        hwnd = self._cache_hwnd()
        if not hwnd:
            self.logger.warning("拿不到主窗口句柄，主窗口未隐藏")
            return
        try:
            # 用 SW_MINIMIZE(6) 而不是 SW_HIDE(0)：
            # SW_HIDE 会让窗口从任务栏消失，而 SW_RESTORE(9) 只对"最小化"
            # 有效 —— 一旦恢复逻辑出岔子就再也回不到主界面了。
            # 最小化后任务栏仍有图标，用户自己也能点回来。
            ctypes.windll.user32.ShowWindow(hwnd, 6)      # SW_MINIMIZE
            self.logger.info("主窗口已最小化（点任务栏图标或用 Mini 窗的"
                             "『恢复主窗口』都能回来）")
        except Exception as e:
            self.logger.error(f"隐藏主窗口失败: {e}")

    def restore_from_mini(self):
        """从 Mini 窗恢复主窗口。"""
        hwnd = self._cache_hwnd()
        if not hwnd:
            # 恢复不了就保持 Mini 窗显示，用户还能再点一次
            self.logger.warning("拿不到主窗口句柄，无法恢复主窗口")
            return
        try:
            u = ctypes.windll.user32
            u.ShowWindow(hwnd, 9)          # SW_RESTORE（恢复最小化）
            u.SetForegroundWindow(hwnd)
            self.logger.info("主窗口已恢复")
            if self.mini:
                self.mini.hide()
        except Exception as e:
            self.logger.error(f"恢复主窗口失败: {e}")

    def _update_mini(self):
        if not self.mini:
            return
        try:
            self.mini.update_status(
                status="运行中" if self._task_running else "就绪",
                today_count=self._today_count(),
                current_friend=self._current_friend,
                countdown=self._next_run_text(),
                status_color=to_hex(C_AMBER) if self._task_running
                else to_hex(C_GREEN),
            )
        except Exception as e:
            self.logger.debug(f"Mini 更新失败: {e}")

    def _today_count(self):
        try:
            from services.send_log import get_today_stats
            return get_today_stats().get('success', 0)
        except Exception:
            return 0

    def _next_run_text(self):
        if self.scheduler.enabled:
            return self.scheduler.time_str
        return "调度已禁用"

    # ─── 后台刷新循环 ───

    def _refresh_history_safe(self):
        try:
            with dpg_locked():
                if self.tags.exists('history_table'):
                    self.page_history.refresh()
        except Exception:
            pass

    def _start_background_loop(self):
        """双档节流：重采样 2.5s 一次；Mini 窗请求 0.2s 检查。"""
        def loop():
            # 不要跨线程调用 dpg.is_dearpygui_running()：DPG 尚未进入渲染
            # 循环时该调用会崩掉整个进程（静默段错误，无 traceback）。
            # 这里用进程内标志位判断生命周期。
            time.sleep(1.0)      # 让 DPG 先进入渲染循环
            last_heavy = 0.0
            while self._running:
                try:
                    now = time.monotonic()
                    if not self._dpg_hwnd:
                        # 窗口是 build 之后才创建的，句柄要补一次
                        self._cache_hwnd()
                    if now - last_heavy >= 2.5:
                        last_heavy = now
                        # 慢 I/O 必须放锁外：跨进程窗口探测 / 进程采样都可能
                        # 阻塞，若在持有 DPG 全局 mutex 时阻塞，主线程渲染
                        # 会拿不到锁，窗口直接变成"未响应"。
                        state = self.page_dashboard.collect_state()
                        proc = get_process_stats()
                        with dpg_locked():
                            self.page_dashboard.refresh(state)
                            self.page_monitor.refresh(proc)
                            if self.tags.exists('time_text'):
                                dpg.set_value(self.tags.get('time_text'),
                                             datetime.now().strftime('%H:%M:%S'))

                    if self.mini:
                        self._update_mini()
                        if self.mini.stop_requested.is_set():
                            self.mini.stop_requested.clear()
                            self.stop_task()
                        if self.mini.restore_requested.is_set():
                            self.mini.restore_requested.clear()
                            self.restore_from_mini()
                except Exception as e:
                    self.logger.debug(f"后台循环异常: {e}")
                time.sleep(0.2)

        threading.Thread(target=loop, daemon=True).start()

    def destroy(self):
        self._running = False
        self.scheduler.stop()
        if self.mini:
            try:
                self.mini.destroy()
            except Exception:
                pass
