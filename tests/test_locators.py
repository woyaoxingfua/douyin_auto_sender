# -*- coding: utf-8 -*-
"""定位器层测试：重点验证「降级链」—— 这正是应对抖音改版的核心结构。

设计前提：文字识别会失效（改版后按钮改名/挪位），这时必须自动
降级到模板图 -> 锚点 -> 坐标，而不是整条流程报废。
"""
import os

import pytest
from PIL import Image

from core.locators import (AnchorLocator, AnyLocator, PointLocator,
                           TemplateLocator, TextLocator, from_config)

BLANK = Image.new("RGB", (400, 200), (20, 20, 20))


class FakeCapture:
    def __init__(self, img):
        self._img = img
        self._rect = (100, 50, 400, 200)

    @property
    def rect(self):
        return self._rect

    def capture(self):
        return self._img.copy()


class FakeOcr:
    """按脚本吐 OCR 块。"""

    def __init__(self, blocks=None):
        self._blocks = blocks or []
        self.calls = 0

    def recognize_text_with_bbox(self, img, region=None):
        self.calls += 1
        return self._blocks


class FakeDetector:
    def __init__(self, blocks=None, anchors=None):
        self.ocr = FakeOcr(blocks)
        self._anchors = anchors or {}

    def detect(self, img):
        return "HOME", self._anchors


class FakeCtx:
    def __init__(self, blocks=None, anchors=None, img=None):
        self.capture = FakeCapture(img or BLANK)
        self.detector = FakeDetector(blocks, anchors)
        self._img = img or BLANK

    def snapshot(self, max_age=None):
        return self._img

    def detect_current(self):
        return self.detector.detect(self._img)


# ─── 文字定位 ───

def test_text_locator_finds_text():
    ctx = FakeCtx(blocks=[{"words": "消息", "center": (50, 10)}])
    loc = TextLocator("消息", roi=(0.0, 0.0, 1.0, 1.0))
    assert loc.find(ctx) == (50, 10)


def test_text_locator_accepts_candidates():
    """改版后按钮改名：候选列表里加一个就能继续用。"""
    ctx = FakeCtx(blocks=[{"words": "私信", "center": (70, 12)}])
    loc = TextLocator(["消息", "私信"], roi=(0.0, 0.0, 1.0, 1.0))
    assert loc.find(ctx) == (70, 12)


def test_text_locator_exact_distinguishes_prefix():
    """「发送消息」（输入框占位）不能当成「发送」按钮。"""
    ctx = FakeCtx(blocks=[{"words": "发送消息", "center": (10, 10)}])
    assert TextLocator("发送", roi=(0.0, 0.0, 1.0, 1.0),
                       exact=True).find(ctx) is None
    # 子串模式则会误命中（这正是老实现点错输入框的原因）
    assert TextLocator("发送", roi=(0.0, 0.0, 1.0, 1.0),
                       exact=False).find(ctx) == (10, 10)


def test_text_locator_roi_offset():
    ctx = FakeCtx(blocks=[{"words": "发送", "center": (10, 20)}])
    loc = TextLocator("发送", roi=(0.5, 0.5, 0.5, 0.5))
    x, y = loc.find(ctx)
    # ROI 起点要加回去，否则所有命中都会聚到窗口左上角
    assert x == int(0.5 * 400) + 10
    assert y == int(0.5 * 200) + 20


# ─── 坐标 / 锚点定位 ───

def test_point_locator_scales_with_window():
    ctx = FakeCtx()
    pt = PointLocator(0.5, 0.25).find(ctx)
    assert pt == (200, 50)


def test_anchor_locator_uses_detector():
    ctx = FakeCtx(anchors={"sixin_entry": (321, 45)})
    assert AnchorLocator("sixin_entry").find(ctx) == (321, 45)
    assert AnchorLocator("nope").find(ctx) is None


# ─── 降级链 ───

def test_any_locator_falls_back_in_order():
    """文字找不到 -> 降级到锚点 -> 再降级到坐标。"""
    ctx = FakeCtx(blocks=[], anchors={})
    loc = AnyLocator(
        TextLocator("消息", roi=(0.0, 0.0, 1.0, 1.0)),
        AnchorLocator("sixin_entry"),
        PointLocator(0.25, 0.5),
    )
    # 文字和锚点都没有时，落到坐标兜底
    assert loc.find(ctx) == (100, 100)


def test_any_locator_prefers_earlier_strategy():
    """前面的策略命中时就不该再走后面的（避免低质量定位覆盖高质量定位）。"""
    ctx = FakeCtx(blocks=[{"words": "消息", "center": (50, 10)}],
                  anchors={"sixin_entry": (999, 999)})
    loc = AnyLocator(
        TextLocator("消息", roi=(0.0, 0.0, 1.0, 1.0)),
        AnchorLocator("sixin_entry"),
    )
    assert loc.find(ctx) == (50, 10)


def test_any_locator_survives_strategy_exception():
    """某个策略抛异常时继续尝试下一个（改版后模板损坏也不能卡死流程）。"""
    class Boom:
        kind = "boom"

        def find(self, ctx):
            raise RuntimeError("模板损坏")

        def describe(self):
            return "boom"

    ctx = FakeCtx(blocks=[], anchors={})
    loc = AnyLocator(Boom(), PointLocator(0.5, 0.5))
    assert loc.find(ctx) == (200, 100)


# ─── 配置构造 ───

def test_from_config_builds_chain():
    loc = from_config({
        "text": ["消息"],
        "templates": ["control_images/x.png"],
        "anchor": "sixin_entry",
        "point": [0.5, 0.5],
        "roi": [0.0, 0.0, 1.0, 1.0],
    })
    assert isinstance(loc, AnyLocator)
    assert len(loc.locators) == 4


def test_from_config_single_strategy():
    loc = from_config({"point": [0.5, 0.5]})
    assert isinstance(loc, PointLocator)


def test_from_config_empty_returns_none():
    assert from_config({}) is None
    assert from_config(None) is None


# ─── 模板定位 ───

def test_template_locator_missing_file_returns_none():
    loc = TemplateLocator(os.path.join("does", "not", "exist.png"))
    assert loc.find(FakeCtx()) is None


def test_template_locator_matches_drawn_square():
    """模板定位应找回模板在画面中的位置。

    模板用带结构的图案（不是纯色块）—— TM_CCOEFF_NORMED 在大面积
    平坦区域会出现虚假峰值，纯色模板测不出真实行为。
    """
    import numpy as np

    rng = np.random.RandomState(42)
    hay = rng.randint(0, 255, (200, 400, 3), dtype=np.uint8)
    hay_img = Image.fromarray(hay)
    tpl = Image.fromarray(hay[80:120, 200:240].copy())

    tmp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "_tpl_test.png")
    tpl.save(tmp)
    try:
        ctx = FakeCtx(img=hay_img)
        loc = TemplateLocator(tmp, threshold=0.9, scales=(1.0,))
        pt = loc.find(ctx)
        assert pt is not None
        # 命中中心应落在模板原位置附近
        assert abs(pt[0] - 220) <= 4 and abs(pt[1] - 100) <= 4
    finally:
        os.remove(tmp)
