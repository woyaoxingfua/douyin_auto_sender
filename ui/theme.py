# -*- coding: utf-8 -*-
"""主题与配色。

结构：每套主题 = 全局基底(mvAll) + 组件专属(按钮 / 标签页 / 卡片 / 输入框)。
全局基底只管背景、文字层级、间距、圆角；组件专属负责各自的交互态，
避免用同一组颜色硬凑所有控件（那样按钮和标签页会长得一模一样）。
"""
import dearpygui.dearpygui as dpg

# ─── 暗色 ───
C_BG = (13, 15, 19)        # 应用底色
C_BG_SOFT = (24, 27, 33)   # 卡片 / 次级面板
C_BG_PANEL = (31, 35, 42)  # 输入框 / 悬浮层
C_BORDER = (46, 51, 61)
C_TEXT = (228, 232, 240)   # 正文
C_TEXT_DIM = (148, 155, 170)
C_TEXT_MUTE = (100, 107, 122)
C_AMBER = (250, 178, 5)    # 主强调
C_AMBER_DIM = (176, 118, 3)
C_GREEN = (52, 199, 123)
C_RED = (239, 92, 92)
C_YELLOW = (250, 204, 21)
C_BLUE = (96, 165, 250)

# ─── 亮色 ───
L_BG = (246, 247, 249)
L_BG_SOFT = (255, 255, 255)
L_BG_PANEL = (240, 242, 245)
L_BORDER = (223, 226, 231)
L_TEXT = (24, 28, 36)
L_TEXT_DIM = (94, 101, 115)
L_TEXT_MUTE = (140, 146, 158)
L_AMBER = (201, 106, 4)
L_AMBER_DIM = (168, 92, 6)
L_GREEN = (22, 163, 74)
L_RED = (220, 38, 38)
L_YELLOW = (202, 138, 4)
L_BLUE = (37, 99, 235)

# ─── 形状 ───
RADIUS = 6        # 控件圆角
CARD_PAD = 18, 14  # 卡片内边距 (x, y)
GAP = 14          # 元素间距


def to_hex(rgb) -> str:
    """RGB 元组 -> '#rrggbb'（Mini 悬浮窗用 tkinter，只认十六进制）。"""
    return '#%02x%02x%02x' % tuple(rgb)


def build_themes() -> dict:
    """构建暗/亮两套主题，返回 {'dark': tag, 'light': tag}。"""
    return {'dark': _build_one(True), 'light': _build_one(False)}


def _build_one(dark_mode: bool):
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvButton):
            _button(theme, dark_mode)
        with dpg.theme_component(dpg.mvTab):
            _tab(theme, dark_mode)
        with dpg.theme_component(dpg.mvChildWindow):
            _card(theme, dark_mode)
        with dpg.theme_component(dpg.mvAll):
            _base(theme, dark_mode)
    return theme


def build_primary_button() -> int:
    """主操作按钮（实心强调色），给「立即执行任务」这类关键动作。"""
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button, C_AMBER)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (255, 196, 52))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, C_AMBER_DIM)
            dpg.add_theme_color(dpg.mvThemeCol_Text, (26, 21, 8))
            dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, RADIUS)
            dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 8, 4)
    return theme


def _base(theme, dark_mode: bool):
    """全局基底：背景、三级文字、间距、圆角。"""
    bg = C_BG if dark_mode else L_BG
    bg_soft = C_BG_SOFT if dark_mode else L_BG_SOFT
    bg_panel = C_BG_PANEL if dark_mode else L_BG_PANEL
    border = C_BORDER if dark_mode else L_BORDER
    text = C_TEXT if dark_mode else L_TEXT
    text_dim = C_TEXT_DIM if dark_mode else L_TEXT_DIM
    text_mute = C_TEXT_MUTE if dark_mode else L_TEXT_MUTE
    accent = C_AMBER if dark_mode else L_AMBER

    dpg.add_theme_color(dpg.mvThemeCol_WindowBg, bg)
    dpg.add_theme_color(dpg.mvThemeCol_ChildBg, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_PopupBg, bg_panel)
    dpg.add_theme_color(dpg.mvThemeCol_MenuBarBg, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TitleBg, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TitleBgActive, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_Text, text)
    dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, text_mute)
    dpg.add_theme_color(dpg.mvThemeCol_TextSelectedBg, (58, 63, 74) if dark_mode
                       else (214, 222, 236))
    dpg.add_theme_color(dpg.mvThemeCol_FrameBg, bg_panel)
    dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered,
                       (40, 45, 54) if dark_mode else (230, 233, 238))
    dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive,
                       (45, 50, 60) if dark_mode else (222, 226, 232))
    dpg.add_theme_color(dpg.mvThemeCol_Border, border)
    dpg.add_theme_color(dpg.mvThemeCol_Separator, border)
    dpg.add_theme_color(dpg.mvThemeCol_Header, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, bg_panel)
    dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, bg_panel)
    dpg.add_theme_color(dpg.mvThemeCol_ScrollbarBg, (0, 0, 0, 0))
    dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrab, border)
    dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabHovered, text_mute)
    dpg.add_theme_color(dpg.mvThemeCol_ScrollbarGrabActive, text_dim)
    dpg.add_theme_color(dpg.mvThemeCol_CheckMark, accent)
    dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, accent)
    dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, accent)

    # 小圆角：直角偏"调试工具"，圆角更像成品桌面应用
    dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_PopupRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_ScrollbarRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_GrabRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_TabRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 16, 14)
    dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 10, 5)
    dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, GAP, 10)
    dpg.add_theme_style(dpg.mvStyleVar_ItemInnerSpacing, 8, 6)
    dpg.add_theme_style(dpg.mvStyleVar_ScrollbarSize, 11)
    dpg.add_theme_style(dpg.mvStyleVar_GrabMinSize, 10)


def _button(theme, dark_mode: bool):
    """次级按钮：面板底 + 细边框，hover 提亮，按下用强调色。

    注意：DPG 没有 ImGui 的 TextHovered/TextActive 单独主题色，
    按钮文字色统一走 mvThemeCol_Text。
    """
    bg = C_BG_PANEL if dark_mode else L_BG_PANEL
    bg_hover = (40, 45, 54) if dark_mode else (232, 235, 240)
    accent = C_AMBER if dark_mode else L_AMBER
    text = C_TEXT if dark_mode else L_TEXT

    dpg.add_theme_color(dpg.mvThemeCol_Button, bg)
    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, bg_hover)
    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, accent)
    dpg.add_theme_color(dpg.mvThemeCol_Text, text)
    dpg.add_theme_color(dpg.mvThemeCol_Border, C_BORDER if dark_mode else L_BORDER)
    dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 1)
    dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, RADIUS)


def _tab(theme, dark_mode: bool):
    """标签页：深色底 + 顶部强调线。

    注意：DPG 把 mvThemeCol_TabSelected 画成选中标签的**背景**（不是文字色），
    所以强调色放在 TabSelectedOverline（顶部细线）上，文字仍走 Text。
    """
    bg_soft = C_BG_SOFT if dark_mode else L_BG_SOFT
    bg = C_BG if dark_mode else L_BG
    bg_panel = C_BG_PANEL if dark_mode else L_BG_PANEL
    text_dim = C_TEXT_DIM if dark_mode else L_TEXT_DIM
    text_mute = C_TEXT_MUTE if dark_mode else L_TEXT_MUTE
    accent = C_AMBER if dark_mode else L_AMBER

    dpg.add_theme_color(dpg.mvThemeCol_Tab, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TabHovered, bg_panel)
    dpg.add_theme_color(dpg.mvThemeCol_TabActive, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TabSelected, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TabSelectedOverline, accent)
    dpg.add_theme_color(dpg.mvThemeCol_TabDimmed, text_mute)
    dpg.add_theme_color(dpg.mvThemeCol_TabDimmedSelected, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TabDimmedSelectedOverline, accent)
    dpg.add_theme_color(dpg.mvThemeCol_TabUnfocused, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_TabUnfocusedActive, bg_soft)
    dpg.add_theme_color(dpg.mvThemeCol_Text, text_dim)
    dpg.add_theme_style(dpg.mvStyleVar_TabRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_TabBorderSize, 0)
    dpg.add_theme_style(dpg.mvStyleVar_TabBarBorderSize, 0)
    dpg.add_theme_style(dpg.mvStyleVar_TabBarOverlineSize, 2)


def _card(theme, dark_mode: bool):
    """卡片（child_window）：独立表面色 + 细边框，与底色拉开层次。"""
    dpg.add_theme_color(dpg.mvThemeCol_ChildBg,
                       C_BG_SOFT if dark_mode else L_BG_SOFT)
    dpg.add_theme_color(dpg.mvThemeCol_Border,
                       C_BORDER if dark_mode else L_BORDER)
    dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, RADIUS)
    dpg.add_theme_style(dpg.mvStyleVar_ChildBorderSize, 1)
    dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, *CARD_PAD)
