# -*- coding: utf-8 -*-
"""页面状态检测（v7，对应 MaaFramework 的 recognition 层）。

核心思想：**先断言状态，再决定动作**（老项目最大毛病是"无法确认当前
打开的是不是消息页"——盲目 hover 私信入口，人在小窗里找全屏的按钮）。

状态定义（2026-12-21 真机实测校准）：

  HOME          面板关闭态：右侧面板没展开，只有顶栏导航
  MESSAGE_LIST  会话列表态：右侧展开「消息 (99+)」面板，含搜索框和会话条目
  CHAT_OPEN     会话打开态：右侧展开单个聊天，底部有「发送消息」输入框
  UNKNOWN       无法判定（弹窗遮罩/加载中/别的页面）

抖音 PC 客户端的右侧面板有**两级**：先展开「消息」列表，再点某个会话
展开聊天。两者要靠互不重叠的特征区分（见 PageDetector 的判据注释）：
  - 只有聊天态有底部「发送消息」输入框
  - 只有列表态有面板标题「消息 (99+)」和搜索框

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

# 窗口相对 ROI（x, y, w, h 比例）——按实测校准（2026-12-21 真机）
#
# 抖音 PC 客户端是【三态】结构，必须靠互不重叠的特征区分：
#
#   ① 面板关闭态  右侧什么都不展开
#   ② 会话列表态  右侧展开「消息 (99+)」面板：标题 + 搜索框 + 会话条目
#   ③ 会话打开态  右侧展开单个聊天：好友名标题 + 底部「发送消息」输入框
#
# 关键：这三态在「顶栏」「主内容区」上的文字高度相似，只有右侧面板
# 才有区分性特征。旧版把 ROI 开到 (0.30,0.03,0.70,0.97) 覆盖整个右侧，
# 于是个人主页上的好友昵称也被当成"列表里有这个好友"，
# 面板是否打开判不出来 —— 流程就以为已经进了列表，直接在主页上乱滚。
ROI_TOP_NAV = (0.60, 0.00, 0.40, 0.075)    # 顶部导航条（消息/通知/投稿）
# 右侧面板的「标题行 + 搜索框」合并区：列表态是「消息 (99+)」+「搜索」，
# 会话态是好友昵称（+ 未读数），两者互不重叠。
#
# 裁剪尺寸是**实测踩出来的**（12-21 真机）：
#   (0.75,0.085,0.19,0.05)  -> 列表态 ['消息','(+66)']，但读不到搜索框
#   (0.75,0.085,0.19,0.12)  -> 列表态 ['(+66).','q搜索']，「消息」被吞
#   (0.755,0.085,0.185,0.115)-> 列表态 ['消息(99+)','q搜索']  ← 两样都在
#   同宽下会话态读出 ['99+','王佳豪','978']，与列表态不冲突。
# 合并成一块，一次 OCR 就能判完，比分开扫快一倍。
ROI_PANEL_TITLE = (0.755, 0.085, 0.185, 0.115)
# 右侧面板的会话条目区：找好友就在这里找（**不能**再开宽）
ROI_CONV_LIST = (0.75, 0.19, 0.25, 0.81)
# 聊天输入区（面板底部）：会话态才有「发送消息」占位提示
ROI_CHAT_INPUT = (0.72, 0.90, 0.26, 0.08)
# 兼容旧名（外部代码/测试引用）
ROI_LIST_HEAD = ROI_PANEL_TITLE
ROI_CHAT_TOP = ROI_PANEL_TITLE
ROI_PANEL_SEARCH = ROI_PANEL_TITLE
ROI_FRIEND_LIST = ROI_CONV_LIST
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

    # ── 三态判据（真机实测，三者互不重叠）──
    #
    #   会话打开态 CHAT_OPEN : 面板底部出现「发送消息」占位提示
    #   会话列表态 MESSAGE_LIST: 面板标题是「消息」+ 搜索框存在
    #   面板关闭态 HOME      : 顶栏有「消息」入口，右侧面板没展开
    #
    # 「发送消息」是唯一只在会话打开态出现的文字，优先级最高；
    # 「消息 (99+)」标题 + 「搜索」框共同确认列表态（单靠 99+ 不够，
    # 顶栏的未读徽标也是 99+）。

    CHAT_EXIT_WORDS = ["退出会话", "退出"]
    SEARCH_WORDS = ["搜索", "查找"]
    # 面板标题「消息 (99+)」的识别对裁剪范围敏感：有时读成整块
    # 「消息(99+)」，有时读成「消息」+「(+66)」两块 —— 两种都认。
    LIST_TITLE_WORDS = ["消息", "消息("]
    HOME_NAV_WORDS = ["消息", "私信"]
    # 私信面板展开后，底部输入框会出现占位提示。
    # 抖音 PC 私信是**右侧展开面板**（不是独立聊天页），压根没有
    # 「退出会话」按钮 —— 靠退出按钮判 CHAT_OPEN 会永远判不出来，
    # 必须改用输入框占位提示作为"面板已打开"的证据。
    CHAT_INPUT_WORDS = ["发送消息", "发消息", "输入消息"]

    def __init__(self, ocr_client, roi_top_nav=ROI_TOP_NAV,
                 roi_panel_title=ROI_PANEL_TITLE,
                 roi_chat_input=ROI_CHAT_INPUT):
        self.ocr = ocr_client
        self.roi_top_nav = roi_top_nav
        self.roi_panel_title = roi_panel_title
        self.roi_chat_input = roi_chat_input

    def detect(self, img):
        """识别页面状态。

        返回 (state, anchors)：
          state   : HOME / MESSAGE_LIST / CHAT_OPEN / UNKNOWN
          anchors : dict，各锚点的【窗口相对】坐标：
              sixin_entry   顶栏消息入口（HOME 时有）
              search_box    面板搜索框（MESSAGE_LIST 时有）
              panel_title   面板标题（MESSAGE_LIST 时有）
              chat_input    聊天输入框（CHAT_OPEN 时有）

        判定顺序按「最可靠的结论优先」：
          1. 会话态 —— 底部有「发送消息」，别的状态绝不会有
          2. 列表态 —— 面板标题是「消息」且有「搜索」框
          3. 关闭态 —— 顶栏有「消息」入口
        """
        anchors = {}
        if img is None:
            return UNKNOWN, anchors

        # OCR 次数直接决定状态判定速度（每次 ~0.4s），
        # 而 poll_until 只有一个 8s 窗口，所以按"最可能的结论优先"排序，
        # 一旦能定状态就立刻返回，不再扫后面的 ROI。

        # ① 会话态：底部输入框占位提示「发送消息」
        input_blocks = _ocr_blocks(_roi_crop(img, self.roi_chat_input), self.ocr)
        input_center = None
        for word in self.CHAT_INPUT_WORDS:
            input_center = _find_text(input_blocks, word)
            if input_center:
                anchors['chat_input'] = self._roi_to_img_coords(
                    input_center, self.roi_chat_input, img)
                break
        if input_center:
            return CHAT_OPEN, anchors

        # ② 面板标题行 + 搜索框（合并成一次 OCR）-> 会话列表态
        panel_blocks = _ocr_blocks(
            _roi_crop(img, self.roi_panel_title), self.ocr)

        search_center = None
        for word in self.SEARCH_WORDS:
            search_center = _find_text(panel_blocks, word)
            if search_center:
                anchors['search_box'] = self._roi_to_img_coords(
                    search_center, self.roi_panel_title, img)
                break

        title_center = None
        for word in self.LIST_TITLE_WORDS:
            title_center = _find_text(panel_blocks, word)
            if title_center:
                anchors['panel_title'] = self._roi_to_img_coords(
                    title_center, self.roi_panel_title, img)
                break

        # 标题 + 搜索框同时在 -> 确定是会话列表页
        # （只有标题不够：主页顶部也有「消息」；只有搜索框不够：
        #  主页顶部有「搜索你感兴趣的内容」）
        if search_center and title_center:
            return MESSAGE_LIST, anchors

        # ③ 顶栏消息入口 -> 面板关闭（首页）
        nav_blocks = _ocr_blocks(_roi_crop(img, self.roi_top_nav), self.ocr)
        sixin_center = None
        for word in self.HOME_NAV_WORDS:
            sixin_center = _find_text(nav_blocks, word)
            if sixin_center:
                anchors['sixin_entry'] = self._roi_to_img_coords(
                    sixin_center, self.roi_top_nav, img)
                break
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
