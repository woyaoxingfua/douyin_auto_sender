# -*- coding: utf-8 -*-
"""定位器层：把「怎么找目标」从流程里彻底抽出来。

背景
----
抖音客户端改版频繁：今天按钮上写「消息」，改版后可能写成「私信」；
文字位置挪了、字体变了，OCR 就认不出来。如果把「找消息入口」这种
识别细节直接写死在流程里，抖音一更新版整条流水线就报废。

所以这里把定位抽象成可插拔策略，一个目标可以挂一串策略依次尝试：

    文字识别(OCR)  ->  图片模板匹配  ->  状态锚点  ->  比例坐标兜底

前一种失效自动降级到后一种，改版时最多更新模板图或配置，
不用改流程代码。

所有定位器统一返回【窗口相对坐标】，调用方永远不碰屏幕绝对坐标。
"""
import logging
import os
from typing import Optional, Tuple

from core.page_state import _find_text, _normalize, _ocr_blocks, _roi_crop

logger = logging.getLogger(__name__)

Point = Tuple[int, int]

# ── 识别模式 ──
#   auto  : 默认。文字优先（OCR 更快更准），图标类目标再靠模板图兜底
#   ocr   : 仅文字识别
#   image : 仅图片模板匹配
#   both  : 图像优先，失败再文字（沿用 v6 语义 —— 按钮变图标时图像更稳）
MODE_AUTO = 'auto'
MODE_OCR = 'ocr'
MODE_IMAGE = 'image'
MODE_BOTH = 'both'
MODES = (MODE_AUTO, MODE_OCR, MODE_IMAGE, MODE_BOTH)

MODE_LABELS = {
    MODE_AUTO: '自动（文字优先）',
    MODE_OCR: '仅文字识别',
    MODE_IMAGE: '仅图像匹配',
    MODE_BOTH: '图像优先（v6 语义）',
}

# 好友级识别模式的 UI 选项（下标与取值一一对应）
RECOGNIZE_MODE_CHOICES = ["跟随全局", "仅文字识别", "仅图像匹配", "图像优先"]
RECOGNIZE_MODE_VALUES = ["", MODE_OCR, MODE_IMAGE, MODE_BOTH]


class Locator:
    """定位器基类：在窗口截图里找一个目标，返回窗口相对坐标。"""

    #: 策略名（用于日志与降级链追踪）
    kind = "base"

    def find(self, ctx) -> Optional[Point]:
        raise NotImplementedError

    def describe(self) -> str:
        return self.kind

    def __repr__(self) -> str:
        return f"<{self.describe()}>"


# ────────────────────────────── 文字识别 ──────────────────────────────

class TextLocator(Locator):
    """按文字定位（OCR）。

    text 可以是单个字符串，也可以是候选列表 —— 抖音改版把「消息」
    改成「私信」时，只要把候选补进配置就行，代码不用动。

    roi: 窗口相对比例区域 (x, y, w, h)，限定搜索范围；
         传 None 表示全窗口搜索。
    exact: True 要求 OCR 块与文字完全相等（区分「发送」与「发送消息」）。
    """

    kind = "text"

    def __init__(self, text, roi=None, exact: bool = False,
                 min_confidence: float = 0.5):
        if isinstance(text, str):
            text = [text]
        self.texts = list(text)
        self.roi = roi
        self.exact = exact
        self.min_confidence = min_confidence

    def find(self, ctx) -> Optional[Point]:
        img = ctx.snapshot()
        if img is None:
            return None
        W, H = img.size
        sub = _roi_crop(img, self.roi)
        blocks = _ocr_blocks(sub, ctx.detector.ocr)
        for t in self.texts:
            hit = _find_text(blocks, t, exact=self.exact)
            if hit:
                x = int(self.roi[0] * W + hit[0]) if self.roi else int(hit[0])
                y = int(self.roi[1] * H + hit[1]) if self.roi else int(hit[1])
                logger.debug(f"TextLocator 命中 {t!r} -> ({x},{y})")
                return (x, y)
        return None

    def describe(self) -> str:
        return f"text({','.join(self.texts)})"


# ────────────────────────────── 图片模板匹配 ──────────────────────────────

class TemplateLocator(Locator):
    """按图片模板定位（多尺度模板匹配）。

    文字识别失效时的主力方案：图标类目标（消息铃铛、发送按钮）
    没有文字，只能靠模板图。

    scales: 多尺度搜索，抵消抖音改版导致的图标尺寸变化。
    threshold: 匹配度阈值（0~1），越高越严格。
    """

    kind = "template"

    def __init__(self, template_path: str, roi=None, threshold: float = 0.75,
                 scales=(1.0, 0.9, 1.1), grayscale: bool = True):
        self.template_path = template_path
        self.roi = roi
        self.threshold = threshold
        self.scales = tuple(scales)
        self.grayscale = grayscale

    def _load_template(self):
        import cv2
        if not os.path.exists(self.template_path):
            logger.debug(f"模板图不存在: {self.template_path}")
            return None
        tpl = cv2.imread(self.template_path, cv2.IMREAD_GRAYSCALE
                         if self.grayscale else cv2.IMREAD_COLOR)
        if tpl is None:
            logger.warning(f"模板图无法读取: {self.template_path}")
        return tpl

    def find(self, ctx) -> Optional[Point]:
        img = ctx.snapshot()
        if img is None:
            return None
        tpl = self._load_template()
        if tpl is None:
            return None

        import cv2
        import numpy as np

        W, H = img.size
        sub = _roi_crop(img, self.roi)
        hay = cv2.cvtColor(np.array(sub.convert('RGB')), cv2.COLOR_RGB2GRAY) \
            if self.grayscale else np.array(sub.convert('RGB'))

        best_val, best_loc = -1.0, None
        best_shape = tpl.shape
        for scale in self.scales:
            if scale == 1.0:
                t = tpl
            else:
                tw = max(4, int(tpl.shape[1] * scale))
                th = max(4, int(tpl.shape[0] * scale))
                if tw > hay.shape[1] or th > hay.shape[0]:
                    continue
                t = cv2.resize(tpl, (tw, th),
                               interpolation=cv2.INTER_AREA
                               if scale < 1 else cv2.INTER_LINEAR)
            if t.shape[0] > hay.shape[0] or t.shape[1] > hay.shape[1]:
                continue
            res = cv2.matchTemplate(hay, t, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val > best_val:
                best_val, best_loc, best_shape = max_val, max_loc, t.shape

        if best_loc is None or best_val < self.threshold:
            logger.debug(f"TemplateLocator 未命中 "
                         f"{os.path.basename(self.template_path)} "
                         f"(最高匹配度 {best_val:.3f} < {self.threshold})")
            return None

        cx = best_loc[0] + best_shape[1] // 2
        cy = best_loc[1] + best_shape[0] // 2
        x = int(self.roi[0] * W + cx) if self.roi else int(cx)
        y = int(self.roi[1] * H + cy) if self.roi else int(cy)
        logger.debug(f"TemplateLocator 命中 "
                     f"{os.path.basename(self.template_path)} "
                     f"({best_val:.3f}) -> ({x},{y})")
        return (x, y)

    def describe(self) -> str:
        return f"template({os.path.basename(self.template_path)})"


# ────────────────────────────── 坐标 / 锚点兜底 ──────────────────────────────

class PointLocator(Locator):
    """按窗口比例坐标定位（最后的兜底）。

    比例坐标不随窗口大小变化（窗口坐标换算在 actions 层做），
    是所有识别手段都失效时唯一还能用的方案。
    """

    kind = "point"

    def __init__(self, x: float, y: float):
        self.x = x
        self.y = y

    def find(self, ctx) -> Optional[Point]:
        rect = ctx.capture.rect
        if not rect:
            return None
        return (int(self.x * rect[2]), int(self.y * rect[3]))

    def describe(self) -> str:
        return f"point({self.x:.3f},{self.y:.3f})"


class AnchorLocator(Locator):
    """按页面状态检测给出的锚点定位。"""

    kind = "anchor"

    def __init__(self, key: str):
        self.key = key

    def find(self, ctx) -> Optional[Point]:
        _state, anchors = ctx.detect_current()
        if not anchors:
            return None
        pt = anchors.get(self.key)
        return tuple(pt) if pt else None

    def describe(self) -> str:
        return f"anchor({self.key})"


# ────────────────────────────── 降级链 ──────────────────────────────

class AnyLocator(Locator):
    """多策略依次尝试：前一个失败自动降级到下一个。

    这是应对「抖音经常更新」的关键结构 —— 一个目标可以同时挂
    文字候选、模板图、锚点、兜底坐标，改版时只损失前面的策略，
    流程本身不用动。
    """

    kind = "any"

    def __init__(self, *locators):
        self.locators = [l for l in locators if l is not None]

    def find(self, ctx) -> Optional[Point]:
        for loc in self.locators:
            try:
                pt = loc.find(ctx)
            except Exception as e:
                logger.debug(f"定位器 {loc.describe()} 异常: {e}")
                continue
            if pt:
                logger.debug(f"定位成功: {loc.describe()} -> {pt}")
                return pt
        return None

    def describe(self) -> str:
        return "any(" + " | ".join(l.describe() for l in self.locators) + ")"


# ────────────────────────────── 构造辅助 ──────────────────────────────

def _apply_mode(locators, mode: str):
    """按识别模式筛选 / 重排定位器。

    auto : 保持原顺序（文字 -> 模板 -> 锚点 -> 坐标）
    ocr  : 只留文字类（其余锚点/坐标保留作兜底）
    image: 只留模板类（其余锚点/坐标保留作兜底）
    both : 模板类排到文字类前面 —— 图像优先
    """
    if not mode or mode == MODE_AUTO:
        return list(locators)
    texts = [l for l in locators if l.kind == 'text']
    images = [l for l in locators if l.kind == 'template']
    others = [l for l in locators if l.kind not in ('text', 'template')]
    if mode == MODE_OCR:
        return texts + others
    if mode == MODE_IMAGE:
        return images + others
    if mode == MODE_BOTH:
        return images + texts + others
    return list(locators)


def from_config(spec: dict) -> Optional[Locator]:
    """按配置构造定位器（配置驱动，抖音改版时只改 config.json）。

    配置格式：
        {
          "mode": "both",                       # 识别模式：auto/ocr/image/both
          "text": ["消息", "私信"],              # 文字候选（可省略）
          "templates": ["control_images/x.png"],  # 模板图（可省略）
          "anchor": "sixin_entry",            # 状态锚点（可省略）
          "point": [0.794, 0.053],            # 比例坐标兜底（可省略）
          "roi": [0.60, 0.00, 0.40, 0.09],    # 搜索区域（可省略）
          "exact": true,                      # 文字是否要求完全相等
          "threshold": 0.75                   # 模板匹配阈值
        }
    """
    if not spec:
        return None
    roi = spec.get('roi')
    roi = tuple(roi) if roi else None
    locators = []

    if spec.get('text'):
        locators.append(TextLocator(spec['text'], roi=roi,
                                    exact=bool(spec.get('exact'))))
    for tpl in spec.get('templates') or []:
        locators.append(TemplateLocator(tpl, roi=roi,
                                        threshold=float(spec.get('threshold', 0.75))))
    if spec.get('anchor'):
        locators.append(AnchorLocator(spec['anchor']))
    if spec.get('point'):
        locators.append(PointLocator(spec['point'][0], spec['point'][1]))

    locators = _apply_mode(locators, spec.get('mode'))
    if not locators:
        return None
    if len(locators) == 1:
        return locators[0]
    return AnyLocator(*locators)
