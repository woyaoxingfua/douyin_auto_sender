# -*- coding: utf-8 -*-
"""模板图工具：抖音改版后更新/校验定位模板。

背景
----
项目对每个界面元素都准备了「文字识别 + 图片模板 + 坐标兜底」三路定位。
抖音改版时最常见的情况是：文字变了/挪位了，但**图标还在** ——
这时只要更新模板图，流程就能继续用，不用改代码。

用法
----
    # 1) 截取某个目标的模板图（ROI 取自 config.json 的 targets 段）
    python tools/capture_target.py capture message_entry

    # 2) 指定 ROI 截取（覆盖配置）
    python tools/capture_target.py capture send_button --roi 0.60,0.80,0.38,0.18

    # 3) 只截一小块（比如按钮图标本身，给一个像素坐标 + 尺寸）
    python tools/capture_target.py capture send_icon --at 1200,860 --size 48x32

    # 4) 检查现有模板在当前抖音窗口还能不能匹配上（改版体检）
    python tools/capture_target.py check

    # 5) 检查指定目标
    python tools/capture_target.py check send_button
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from core.config import config_store, project_path  # noqa: E402

CONTROL_DIR = project_path('control_images')


def _target_spec(name):
    return (config_store.get().get('targets') or {}).get(name) or {}


def _crop_by_roi(img, roi):
    """按窗口相对比例 ROI 裁剪。"""
    W, H = img.size
    x = int(roi[0] * W)
    y = int(roi[1] * H)
    w = int(roi[2] * W)
    h = int(roi[3] * H)
    x = max(0, min(x, W - 1))
    y = max(0, min(y, H - 1))
    w = max(1, min(w, W - x))
    h = max(1, min(h, H - y))
    return img.crop((x, y, x + w, y + h))


def _capture_window():
    """截一张当前抖音窗口的图（只截图，不做任何点击）。"""
    from core.steps import prepare
    ctx = prepare(timeout=10)
    img = ctx.snapshot()
    if img is None:
        raise SystemExit("截图失败：窗口可能已最小化")
    print(f"窗口截图尺寸: {img.size}")
    return img


def cmd_capture(args):
    img = _capture_window()

    if args.at:
        x, y = (int(v) for v in args.at.split(','))
        w, h = (int(v) for v in args.size.lower().split('x'))
        sub = img.crop((x, y, x + w, y + h))
        print(f"按坐标裁剪: ({x},{y}) {w}x{h}")
    else:
        roi = args.roi
        if roi:
            roi = tuple(float(v) for v in roi.split(','))
        else:
            roi = _target_spec(args.name).get('roi')
            if not roi:
                raise SystemExit(
                    f"目标 {args.name!r} 没配 roi，请用 --roi 指定，如 "
                    f"--roi 0.60,0.00,0.40,0.09")
        sub = _crop_by_roi(img, roi)
        print(f"按 ROI 裁剪: {roi} -> {sub.size}")

    out = args.out or os.path.join(CONTROL_DIR, f"douyin_{args.name}.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sub.save(out)
    print(f"已保存模板: {out}  ({sub.size[0]}x{sub.size[1]})")
    print("提示：把它的路径写进 config.json 的 targets.<name>.templates")
    print(f"      例如：\"templates\": [\"{os.path.relpath(out, project_path('.'))}\"]")


def cmd_check(args):
    """体检：当前窗口里，各目标的模板还能不能匹配上。"""
    import cv2
    import numpy as np

    img = _capture_window()
    hay = cv2.cvtColor(np.array(img.convert('RGB')), cv2.COLOR_RGB2GRAY)

    targets = config_store.get().get('targets') or {}
    names = [args.name] if args.name else list(targets.keys())

    print(f"\n{'目标':<16}{'模板':<34}{'匹配度':>8}  结论")
    print("-" * 78)
    for name in names:
        spec = targets.get(name) or {}
        templates = spec.get('templates') or []
        if not templates:
            print(f"{name:<16}{'(无模板)':<34}{'-':>8}  仅靠文字/坐标定位")
            continue
        for tpl_path in templates:
            full = project_path(tpl_path)
            if not os.path.exists(full):
                print(f"{name:<16}{tpl_path:<34}{'-':>8}  [FAIL] 模板文件不存在")
                continue
            tpl = cv2.imread(full, cv2.IMREAD_GRAYSCALE)
            if tpl is None:
                print(f"{name:<16}{tpl_path:<34}{'-':>8}  [FAIL] 无法读取")
                continue
            best = 0.0
            for scale in (1.0, 0.9, 1.1):
                if scale == 1.0:
                    t = tpl
                else:
                    tw, th = max(4, int(tpl.shape[1] * scale)), \
                        max(4, int(tpl.shape[0] * scale))
                    if tw > hay.shape[1] or th > hay.shape[0]:
                        continue
                    t = cv2.resize(tpl, (tw, th),
                                   interpolation=cv2.INTER_AREA if scale < 1
                                   else cv2.INTER_LINEAR)
                if t.shape[0] > hay.shape[0] or t.shape[1] > hay.shape[1]:
                    continue
                res = cv2.matchTemplate(hay, t, cv2.TM_CCOEFF_NORMED)
                best = max(best, float(cv2.minMaxLoc(res)[1]))
            threshold = float(spec.get('threshold', 0.75))
            verdict = "OK" if best >= threshold else "[FAIL] 已失效"
            print(f"{name:<16}{os.path.basename(tpl_path):<34}"
                  f"{best:>8.3f}  {verdict}")

    print("\n体检结束。失效的模板用 capture 子命令重新截取即可。")


def main():
    parser = argparse.ArgumentParser(description="抖音定位模板工具")
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_cap = sub.add_parser('capture', help='截取模板图')
    p_cap.add_argument('name', help='目标名（对应 config.json 的 targets.<name>）')
    p_cap.add_argument('--roi', help='窗口相对比例 ROI，如 0.60,0.00,0.40,0.09')
    p_cap.add_argument('--at', help='窗口像素坐标，如 1200,860')
    p_cap.add_argument('--size', default='48x32', help='配合 --at 的尺寸')
    p_cap.add_argument('--out', help='输出路径')

    p_chk = sub.add_parser('check', help='体检：模板是否还有效')
    p_chk.add_argument('name', nargs='?', help='只检查某个目标')

    args = parser.parse_args()
    if args.cmd == 'capture':
        cmd_capture(args)
    else:
        cmd_check(args)


if __name__ == '__main__':
    main()
