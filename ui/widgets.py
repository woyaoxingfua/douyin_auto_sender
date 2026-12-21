# -*- coding: utf-8 -*-
"""通用 UI 小件（从 dpg_app.py 拆出）：tag 管理 / 日志桥 / toast / 弹窗。"""
import logging
import threading
import time
from datetime import datetime
from contextlib import contextmanager

import dearpygui.dearpygui as dpg

from ui.fonts import strip_unsupported


@contextmanager
def dpg_locked():
    """DearPyGui 非线程安全：工作线程改 UI 前必须锁全局 mutex。"""
    dpg.lock_mutex()
    try:
        yield
    finally:
        dpg.unlock_mutex()


class TagStore:
    """轻量 tag 索引（替代 v6 里散落各处的 set_tag/tag）。"""

    def __init__(self):
        self._tags = {}

    def set(self, key, value):
        self._tags[key] = value

    def get(self, key):
        return self._tags.get(key)

    def exists(self, key):
        v = self._tags.get(key)
        return v is not None and dpg.does_item_exist(v)


def content_width() -> int:
    """视口**配置**宽度（像素）。

    不能用 get_viewport_client_width()：build 阶段窗口还没创建，
    它返回的是 DPG 默认的 1280，会把页面里所有自适应宽度算小一大截。
    get_viewport_width() 拿的是 create_viewport 时设定的值，build 阶段即可用。
    """
    try:
        return max(640, dpg.get_viewport_width() - 40)
    except Exception:
        return 1200


def actual_content_width() -> int:
    """视口**实际**客户区宽度（跟随用户后续缩放窗口）。"""
    try:
        if dpg.is_dearpygui_running():
            w = dpg.get_viewport_client_width()
            if w > 0:
                return max(640, w - 40)
    except Exception:
        pass
    return content_width()


def split_width(count: int, gap: int = 14, min_width: int = 200,
                use_actual: bool = False) -> int:
    """把内容宽度均分成 count 份。

    DPG 里同一行放多个 width=-1 的 item，ImGui 会让第一个吃满剩余空间，
    所以并排卡片必须显式算宽度。
    """
    total = actual_content_width() if use_actual else content_width()
    avail = total - gap * (count - 1)
    return max(min_width, avail // count)


def list_templates():
    """列出 control_images/ 下可用的模板图（相对路径）。

    抖音改版后图标变了，重新截的模板放这里，UI 里就能直接选。
    """
    import os
    from core.config import project_path
    d = project_path('control_images')
    if not os.path.isdir(d):
        return []
    return sorted(f for f in os.listdir(d)
                  if f.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp'))
                  and not f.startswith('preview_'))


def template_path(name: str) -> str:
    """模板图名 -> 项目相对路径。"""
    if not name:
        return ""
    if name.startswith('control_images/'):
        return name
    return f"control_images/{name}"


def page_header(title: str, subtitle: str = ""):
    """统一页面标题：大号强调色标题 + 次要色说明。"""
    from ui.fonts import bind_to_item
    from ui.theme import C_AMBER, C_TEXT_DIM
    item = dpg.add_text(title, color=C_AMBER)
    bind_to_item(item, 32)
    if subtitle:
        dpg.add_text(subtitle, color=C_TEXT_DIM)
    dpg.add_spacer(height=12)


def scrollable_text(height: int = -1, color=None):
    """可滚动的只读文本区（占满剩余高度）。

    DPG 的 input_text 不支持负高度拉伸，用 child_window + text 代替：
    child_window 自带滚动条，text 随内容增高。
    """
    from ui.theme import C_TEXT_DIM
    with dpg.child_window(width=-1, height=height, border=True):
        item = dpg.add_text("", color=color if color is not None else C_TEXT_DIM)
    return item


class GuiLogHandler(logging.Handler):
    """logging -> 界面日志框 + Mini 悬浮窗（线程安全）。"""

    MAX_LINES = 1500

    def __init__(self, tag_store: TagStore, mini_window=None):
        super().__init__()
        self.tags = tag_store
        self.mini = mini_window

    def emit(self, record):
        try:
            msg = self.format(record)
            ts = datetime.fromtimestamp(record.created).strftime('%H:%M:%S')
            prefix = {'ERROR': 'ERR ', 'CRITICAL': 'ERR ', 'WARNING': 'WARN ',
                      'DEBUG': 'DBG '}.get(record.levelname, '')
            line = f"{ts} {prefix}{strip_unsupported(msg)}"

            if self.mini:
                try:
                    self.mini.append_log(line)
                except Exception:
                    pass

            if not dpg.is_dearpygui_running() or not self.tags.exists('log_text'):
                return
            try:
                with dpg_locked():
                    current = dpg.get_value(self.tags.get('log_text'))
                    lines = current.split('\n')
                    if len(lines) > self.MAX_LINES:
                        current = '\n'.join(lines[-1000:])
                    dpg.set_value(self.tags.get('log_text'), current + line + '\n')
            except Exception:
                pass
        except Exception:
            self.handleError(record)


def show_toast(message: str, duration_ms: int = 2000):
    """底部短提示（自动关闭）。"""
    tag = f"toast_{int(time.time() * 1000)}"

    def _close(_s=None, _a=None):
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)

    with dpg.window(label="提示", modal=False, width=320, height=80,
                    pos=[400, 350], tag=tag, no_resize=True, no_collapse=True):
        dpg.add_text(message, wrap=300)
        dpg.add_button(label="好", width=80, height=24, callback=_close)

    def _auto_close():
        time.sleep(duration_ms / 1000)
        _close()

    threading.Thread(target=_auto_close, daemon=True).start()


def show_modal(title: str, content: str, width: int = 500, height: int = 300):
    """模态确认弹窗。"""
    tag = f"modal_{int(time.time() * 1000)}"
    with dpg.window(label=title, modal=True, width=width, height=height,
                    pos=[200, 150], tag=tag):
        dpg.add_text(content, wrap=width - 30)
        dpg.add_button(label="关闭", width=100, height=28,
                       callback=lambda: dpg.delete_item(tag))
