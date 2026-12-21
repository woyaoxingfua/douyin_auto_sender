# -*- coding: utf-8 -*-
"""页面状态检测（v7，对应 MaaFramework 的 recognition 层）。

核心思想：**先断言状态，再决定动作**（老项目最大毛病是"无法确认当前
打开的是不是消息页"——盲目 hover 私信入口，人在小窗里找全屏的按钮）。

状态定义（基于 2026-07-28 真实截图的 OCR 验证结果）：
  HOME          抖音首页：顶部导航有「消息」入口
  MESSAGE_LIST  消息列表页：有「搜索」框 + 会话列表（含 99+ 等）
  CHAT_OPEN     某个聊天会话已打开：有「退出会话」按钮
  UNKNOWN       无法判定（弹窗遮罩/加载中/别的页面）

全部检测跑在【窗口相对坐标】的截图上（WindowCapture.capture() 的返回），
ROI 也是窗口相对比例 —— 换屏幕、改窗口大小都不受影响。
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# 状态常量
HOME = "HOME"
MESSAGE_LIST = "MESSAGE_LIST"
CHAT_OPEN = "CHAT_OPEN"
UNKNOWN = "UNKNOWN"

# 窗口相对 ROI（x, y, w, h 比例）——按实测校准（2026-12-21）
ROI_TOP_NAV = (0.60, 0.00, 0.40, 0.09)    # 顶部导航条（消息/通知/投稿）
# 消息列表头部：这一块能同时读到独立的「搜索」文本和「消息(99+)」标题。
# 裁剪范围很关键 —— 换成更宽的框，OCR 会把「消息(99+)」读成 '+66' + '消息'，
# 就再也认不出列表页了（首页同一位置读到的也只是 '+66'，正好区分得开）。
ROI_LIST_HEAD = (0.60, 0.02, 0.40, 0.15)
ROI_CHAT_TOP = (0.62, 0.04, 0.36, 0.12)   # 聊天窗顶部（退出会话）
ROI_CHAT_INPUT = (0.60, 0.80, 0.38, 0.18)  # 聊天输入区（底部）
ROI_FRIEND_LIST = (0.30, 0.03, 0.70, 0.97)  # 消息面板里的会话/好友列表
ROI_SIDE_NAV = (0.00, 0.05, 0.12, 0.45)    # 左侧竖排导航（精选/推荐/关注/朋友）


def _normalize(text: str) -> str:
    """归一化：去空白、全角转半角、小写（复用 ocr_service 的口径）。"""
    if not text:
        return ""
    out = []
    for ch in str(text):
        code = ord(ch)
        if code == 0x3000:
            continue
        if 0xFF01 <= code <= 0xFF5E:
            ch = chr(code - 0xFEE0)
        out.append(ch)
    return "".join(out).replace(" ", "").replace("\t", "").replace("\n", "").lower()


def _roi_crop(img, roi):
    """按窗口相对比例裁 ROI，返回子图。"""
    if not roi:
        return img
    W, H = img.size
    x = int(roi[0] * W)
    y = int(roi[1] * H)
    w = int(roi[2] * W)
    h = int(roi[3] * H)
    # 防御性 clamp
    x = max(0, min(x, W - 1))
    y = max(0, min(y, H - 1))
    w = max(1, min(w, W - x))
    h = max(1, min(h, H - y))
    return img.crop((x, y, x + w, y + h))


def _ocr_blocks(img, ocr_client):
    """跑一次 OCR，返回 [(归一化文本, bbox_center)，...]（img 相对坐标）。"""
    try:
        results = ocr_client.recognize_text_with_bbox(img, region=None)
    except Exception as e:
        logger.debug(f"OCR异常: {e}")
        return []
    blocks = []
    for item in results:
        norm = _normalize(item.get("words", ""))
        if norm:
            blocks.append((norm, item.get("center", (0, 0))))
    return blocks


def _find_text(blocks, keyword: str, exact: bool = False) -> Optional[tuple]:
    """在 OCR 块里找关键词（归一化子串匹配），返回中心坐标。

    exact=True 时要求整块文字归一化后与关键词完全相等 —— 用于区分
    发送按钮「发送」和输入框占位提示「发送消息」这类包含关系。
    """
    target = _normalize(keyword)
    for norm, center in blocks:
        if (norm == target) if exact else (target in norm):
            return center
    return None


class PageDetector:
    """页面状态检测器：一张截图 -> 状态 + 各锚点窗口坐标。

    用法：
        det = PageDetector(ocr_client)
        state, anchors = det.detect(img)
        if state == page_state.HOME:
            click anchors['sixin_entry']
    """

    # 判定规则（顺序即优先级）：
    #   CHAT_OPEN  : ROI 内出现「退出会话」
    #   MESSAGE_LIST: 「搜索」或列表特征（99+）且没有「退出会话」
    #   HOME       : 顶部导航有「消息」（且非上面两种）
    # 特征词故意用多候选（OCR 对同一 UI 偶发不同读法）

    CHAT_EXIT_WORDS = ["退出会话", "退出"]
    SEARCH_WORDS = ["搜索", "查找"]
    # 「消息 (99+)」标题特征。'99+' 在首页/视频页右上角也有（未读徽标），
    # 单独用它会把视频页误判成列表页 —— 流程因此不依赖这个状态判定，
    # 改用「好友列表里能不能看到已知好友」作为判据。
    LIST_TITLE_WORDS = ["99+", "消息("]
    HOME_NAV_WORDS = ["消息", "私信"]
    # 私信面板展开后，底部输入框会出现占位提示。
    # 抖音 PC 私信是**右侧展开面板**（不是独立聊天页），压根没有
    # 「退出会话」按钮 —— 靠退出按钮判 CHAT_OPEN 会永远判不出来，
    # 必须改用输入框占位提示作为"面板已打开"的证据。
    CHAT_INPUT_WORDS = ["发送消息", "发消息", "输入消息"]

    def __init__(self, ocr_client, roi_top_nav=ROI_TOP_NAV,
                 roi_list_head=ROI_LIST_HEAD, roi_chat_top=ROI_CHAT_TOP,
                 roi_chat_input=ROI_CHAT_INPUT):
        self.ocr = ocr_client
        self.roi_top_nav = roi_top_nav
        self.roi_list_head = roi_list_head
        self.roi_chat_top = roi_chat_top
        self.roi_chat_input = roi_chat_input

    def detect(self, img):
        """识别页面状态。

        返回 (state, anchors)：
          state   : HOME / MESSAGE_LIST / CHAT_OPEN / UNKNOWN
          anchors : dict，各锚点的【窗口相对】坐标：
              sixin_entry   首页私信入口（HOME 时有）
              search_box    消息列表搜索框（MESSAGE_LIST 时有）
              chat_exit     聊天窗退出按钮（CHAT_OPEN 时有）

        判定依据（7-28 真实截图验证）：
          - 首页也有顶部搜索框，所以 MESSAGE_LIST 不能只看"搜索"，
            必须同时看到「消息 (99+)」这类会话列表标题；
          - 首页右上同样有"消息"字样，CHAT 判定要先于 HOME，
            且"退出"字样只认聊天窗顶部 ROI 内的出现。
        """
        anchors = {}
        if img is None:
            return UNKNOWN, anchors

        # OCR 次数直接决定状态判定速度（每次 ~0.4s），
        # 而 poll_until 只有一个 8s 窗口，所以按"最可能的结论优先"排序，
        # 一旦能定状态就立刻返回，不再扫后面的 ROI。

        # 1) 私信面板是否展开：底部输入框占位提示
        #    （抖音 PC 私信是右侧展开面板，没有「退出会话」按钮）
        input_blocks = _ocr_blocks(_roi_crop(img, self.roi_chat_input), self.ocr)
        input_center = None
        for word in self.CHAT_INPUT_WORDS:
            input_center = _find_text(input_blocks, word)
            if input_center:
                anchors['chat_input'] = self._roi_to_img_coords(
                    input_center, self.roi_chat_input, img)
                break

        # 2) 聊天窗顶部：退出按钮（顺带当列表标题的第二来源）
        chat_blocks = _ocr_blocks(_roi_crop(img, self.roi_chat_top), self.ocr)
        exit_center = None
        for word in self.CHAT_EXIT_WORDS:
            exit_center = _find_text(chat_blocks, word)
            if exit_center:
                anchors['chat_exit'] = self._roi_to_img_coords(
                    exit_center, self.roi_chat_top, img)
                break

        if exit_center or input_center:
            return CHAT_OPEN, anchors

        # 3) 消息列表头部：搜索框
        head_blocks = _ocr_blocks(_roi_crop(img, self.roi_list_head), self.ocr)
        search_center = None
        for word in self.SEARCH_WORDS:
            search_center = _find_text(head_blocks, word)
            if search_center:
                anchors['search_box'] = self._roi_to_img_coords(
                    search_center, self.roi_list_head, img)
                break

        # 4) 顶部导航：首页私信入口（同时是列表标题的第三来源）
        nav_blocks = _ocr_blocks(_roi_crop(img, self.roi_top_nav), self.ocr)
        sixin_center = None
        for word in self.HOME_NAV_WORDS:
            sixin_center = _find_text(nav_blocks, word)
            if sixin_center:
                anchors['sixin_entry'] = self._roi_to_img_coords(
                    sixin_center, self.roi_top_nav, img)
                break

        # 列表标题（「消息(99+)」）的识别对裁剪范围极其敏感：同一块文字
        # 在 ROI_LIST_HEAD 里读不到、在 ROI_TOP_NAV 里才读得全（反之亦然）。
        # 所以三处结果取并集 —— 少扫一处就会把列表页误判成首页。
        has_list_title = any(
            _find_text(blocks, w)
            for w in self.LIST_TITLE_WORDS
            for blocks in (head_blocks, chat_blocks, nav_blocks)
        )
        if search_center and has_list_title:
            return MESSAGE_LIST, anchors
        if sixin_center:
            return HOME, anchors

        return UNKNOWN, anchors

    @staticmethod
    def _roi_to_img_coords(center, roi, img):
        """ROI 子图内坐标 -> 整图（窗口）相对坐标。

        v6 的教训：crop 后 OCR 返回子图内坐标，必须加回 ROI 像素偏移，
        否则所有锚点都会聚到窗口左上角。
        """
        if not center:
            return None
        W, H = img.size
        return (int(center[0] + roi[0] * W), int(center[1] + roi[1] * H))
