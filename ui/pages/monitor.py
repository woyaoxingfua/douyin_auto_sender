# -*- coding: utf-8 -*-
"""监控页：进程指标 + 运行日志（从 dpg_app 拆出）。"""
import dearpygui.dearpygui as dpg

from services.process_stats import get_process_stats
from ui.theme import C_AMBER, C_TEXT_DIM
from ui.widgets import TagStore, page_header, scrollable_text


class MonitorPage:
    def __init__(self, tags: TagStore):
        self.tags = tags

    def build(self):
        page_header("进程监控",
                    "本进程 + 子进程的内存/CPU（按需采样，无常驻报警线程）")
        with dpg.child_window(width=420, height=248, border=True):
            self.tags.set('mon_mem', dpg.add_text("内存: —", color=C_AMBER))
            self.tags.set('mon_cpu', dpg.add_text("CPU: —", color=C_AMBER))
            self.tags.set('mon_threads', dpg.add_text("线程: —", color=C_TEXT_DIM))
            self.tags.set('mon_children', dpg.add_text("子进程: 0", color=C_TEXT_DIM))
            dpg.add_button(label="立即采样", width=110, height=26,
                           callback=lambda s, a: self.refresh())

        dpg.add_spacer(height=14)
        dpg.add_text("运行日志", color=C_AMBER)
        dpg.add_button(label="清空显示", width=110, height=24,
                       callback=lambda s, a: dpg.set_value(self.tags.get('log_text'), ''))
        # 日志区占满剩余高度；input_text 不支持负高度，用可滚动的 child_window
        self.tags.set('log_text', scrollable_text())

    def refresh(self, stats=None):
        """更新进程指标。stats 可由调用方在 DPG 锁外预采样后传入。"""
        if stats is None:
            stats = get_process_stats()
        dpg.set_value(self.tags.get('mon_mem'),
                      f"内存: {stats['total_memory_mb']:.0f} MB")
        dpg.set_value(self.tags.get('mon_cpu'),
                      f"CPU: {stats['total_cpu_percent']:.1f} %")
        dpg.set_value(self.tags.get('mon_threads'),
                      f"线程: {stats['thread_count']}")
        dpg.set_value(self.tags.get('mon_children'),
                      f"子进程: {stats['child_count']}")
