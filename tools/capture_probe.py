# -*- coding: utf-8 -*-
"""零动作探针：验证 v7 窗口绑定截图 + 页面状态识别（不点击、不滚动、不按键）。

夜间无人值守可安全运行。用法：

    .venv/Scripts/python.exe tools/capture_probe.py            # 全套检查
    .venv/Scripts/python.exe tools/capture_probe.py --loop 5  # 连续 5 轮观察状态稳定性

输出：
  1. 三种截图模式（print/bitblt/screen）逐个验证，保存 probe_capture_*.png
  2. 用最优截图跑页面状态识别（HOME/MESSAGE_LIST/CHAT_OPEN/UNKNOWN）
  3. 打印窗口 rect / 截图模式 / 识别到的锚点坐标
"""
import argparse
import os
import sys
import time

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

import logging  # noqa: E402

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')


def main():
    parser = argparse.ArgumentParser(description="v7 零动作探针")
    parser.add_argument('--loop', type=int, default=1, help='连续观察轮数（默认 1）')
    parser.add_argument('--interval', type=float, default=2.0, help='轮间隔秒数')
    parser.add_argument('--save-dir', default=PROJECT, help='截图保存目录')
    args = parser.parse_args()

    from core.window_capture import demo_probe, WindowCapture
    from core.page_state import PageDetector
    from core.ocr import RapidLocalOCR

    print("=" * 60)
    print("  v7 零动作探针（不点击/不滚动/不按键，安全）")
    print("=" * 60)

    info = demo_probe(save_dir=args.save_dir)
    if not info.get("ok"):
        print(f"\n× {info.get('error')} —— 请先打开抖音 PC 客户端（窗口可见）")
        sys.exit(2)

    print(f"\n窗口: hwnd={info['hwnd']}  标题={info['title']!r}")
    print(f"DWM 真实边界: {info['rect']}")
    print(f"窗口类: {info.get('window_class', '?')}")
    if info.get("gpu_composited"):
        print("⚠ 该窗口是 GPU 合成（Electron/CEF）。Windows 的 PrintWindow/BitBlt "
              "拿不到新帧，\n  画面会停在首次渲染那一张 —— 尺寸正常但内容是陈旧的，"
              "只有整屏截取能用。\n  因此运行任务时抖音窗口需要保持可见、不被遮挡。")

    print("\n截图模式验证：")
    best_mode = None
    for mode, result in info["modes"].items():
        mark = "√" if result.get("valid") else "×"
        live = result.get("realtime")
        live_mark = {True: "实时", False: "陈旧"}.get(live, "-")
        extra = result.get("saved") or result.get("error", "")
        print(f"  [{mark}] {mode:<7} 画面={live_mark:<4} "
              f"size={result.get('size')}  {extra}")
        if live and best_mode is None:
            best_mode = mode
    if not best_mode:
        print("\n× 没有可用的实时截图模式，请检查：窗口是否最小化/抖音版本")
        sys.exit(3)
    if best_mode != "screen":
        print(f"\n注意：当前实时模式是 {best_mode}")

    # 用可用模式跑状态识别
    from core.window_capture import find_douyin_hwnd
    hwnd = info["hwnd"]
    cap = WindowCapture(hwnd, capture_mode=best_mode)
    detector = PageDetector(RapidLocalOCR())

    prev = None
    for i in range(args.loop):
        img = cap.capture()
        if img is None:
            print(f"\n第 {i + 1} 轮截图失败")
            continue
        img.save(os.path.join(args.save_dir, "last_probe.png"))
        state, anchors = detector.detect(img)
        print(f"\n第 {i + 1}/{args.loop} 轮：")
        print(f"  实际截图模式: {cap._last_mode}  尺寸: {img.size}")
        print(f"  页面状态: {state}")
        if anchors:
            for k, v in anchors.items():
                print(f"  锚点 {k}: 窗口坐标 {v}")
        else:
            print("  （无锚点——若状态是 UNKNOWN，把 last_probe.png 发给维护者看看）")
        # 画面新鲜度：相邻两帧完全一致说明画面没在更新
        if prev is not None and prev.tobytes() == img.tobytes():
            print("  [画面未变化] 若你刚才操作过抖音，说明截图拿到的是陈旧画面")
        prev = img
        if args.loop > 1 and i < args.loop - 1:
            time.sleep(args.interval)

    print("\n探针完成：以上状态即 v7 流水线每步决策的依据。")
    print("下一步真机测试: python -m core.bot --friend 王佳豪")


if __name__ == "__main__":
    main()
