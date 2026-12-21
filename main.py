# -*- coding: utf-8 -*-
"""v7 主入口（薄壳）：日志 + 字体 + DearPyGui 生命周期。

所有逻辑都在 core/ services/ ui/ 里，这里只剩装配。
"""
import ctypes
import logging
import os
import signal
from logging.handlers import RotatingFileHandler

# DPG 中文输入修复
os.environ['PYTHONIOENCODING'] = 'utf-8'

import dearpygui.dearpygui as dpg  # noqa: E402

from core.config import config_store, project_path  # noqa: E402
from ui.fonts import setup_chinese_fonts  # noqa: E402

WINDOW_TITLE = "Douyin Weather Assistant v7"


def enable_dpi_awareness():
    """声明 per-monitor DPI 感知。

    必须在创建任何窗口前调用，否则 GetSystemMetrics 返回的是被系统
    按缩放比虚拟化过的逻辑像素（125% 屏上 1920 会被报成 1536），
    窗口尺寸就会算小一截。
    """
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return True
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
            return True
        except Exception:
            return False


def work_area():
    """屏幕工作区矩形（物理像素，已去掉任务栏）。"""
    try:
        from ctypes import wintypes
        rc = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rc), 0):
            return rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top
    except Exception:
        pass
    try:
        u = ctypes.windll.user32
        return 0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    except Exception:
        return 0, 0, 1920, 1080


def fit_to_screen(margin: int = 0):
    """按工作区铺满窗口。margin=0 表示严丝合缝贴住工作区边缘。"""
    _, _, w, h = work_area()
    return max(900, w - margin * 2), max(600, h - margin * 2)


def setup_logging() -> logging.Logger:
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)
    if logger.hasHandlers():
        logger.handlers.clear()

    file_handler = RotatingFileHandler(
        project_path('run.log'), maxBytes=1_000_000, backupCount=3,
        encoding='utf-8')
    file_handler.setFormatter(
        logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
    logger.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(
        logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
    logger.addHandler(console)

    try:
        config_store.apply_log_level()
    except Exception as e:
        logger.warning(f"应用日志级别失败: {e}")
    return logger


def load_window_size():
    """窗口初始尺寸：compact 用配置值，其余按屏幕工作区铺满。"""
    try:
        ui_cfg = config_store.get().get('ui', {})
        if ui_cfg.get('window_mode') == 'compact':
            return ui_cfg.get('compact_size', [900, 600])
    except Exception:
        pass
    return list(fit_to_screen())


def place_viewport():
    """把窗口对齐到工作区原点（create_viewport 的 x_pos/y_pos 之外的兜底）。

    只改位置、不改尺寸：MoveWindow 改窗口大小会让 DPG 的 framebuffer
    与实际窗口失配，表现为内容只渲染在窗口左上角一小块。
    """
    try:
        x, y, _, _ = work_area()
        dpg.set_viewport_pos([x, y])
    except Exception as e:
        print(f"[ui] 窗口定位失败: {e}")


def main():
    logger = setup_logging()
    logger.info("抖音天气助手 v7 启动中...")

    # 必须在建窗口前声明，否则尺寸算不对
    enable_dpi_awareness()

    # 先建 context 再注册字体（顺序很重要：font_registry 需要已存在的 context）
    dpg.create_context()

    # 字体必须在 viewport 之前注册
    setup_chinese_fonts(default_size=16, large_size=24, huge_size=42)

    size = load_window_size()
    wx, wy, _, _ = work_area()
    dpg.create_viewport(
        title=WINDOW_TITLE,
        width=size[0], height=size[1],
        x_pos=wx, y_pos=wy,
        min_width=900, min_height=600, resizable=True,
    )

    from ui.app import App
    mini = None
    try:
        from ui.mini_window import MiniStatusWindow
        mini = MiniStatusWindow()
    except Exception as e:
        logger.warning(f"Mini 悬浮窗不可用: {e}")

    app = App(logger, mini_window=mini)
    app.build()

    # 顺序不能换：DPG 创建视口时要求 primary window 已存在，
    # 把 build() 挪到 setup_dearpygui() 之后会直接段错误。
    dpg.setup_dearpygui()
    dpg.show_viewport()
    place_viewport()
    try:
        dpg.start_dearpygui()
    finally:
        app.destroy()
        dpg.destroy_context()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    main()
