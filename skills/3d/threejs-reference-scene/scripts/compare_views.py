"""从两个实际页面按相同条件取帧，生成并排对照图。"""

import argparse
import io
import json
import math
import os
from pathlib import Path
from runpy import run_path
import tempfile

from PIL import Image, ImageChops, PngImagePlugin
from playwright.sync_api import sync_playwright


def page_url(value):
    if value.startswith(("http://", "https://", "file://")):
        return value
    return Path(value).resolve(strict=True).as_uri()


def capture(browser, url, args, prepare):
    width, height = args.viewport
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url, wait_until="domcontentloaded")
        page.locator(args.ready).wait_for(state="visible")
        signature = prepare(page, args.view, args.time) if prepare else None
        page.evaluate("async () => { await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); }")
        style = "\n".join(s + " { visibility: hidden !important }" for s in args.hide)
        png = page.screenshot(style=style, scale="css")
        if errors:
            raise RuntimeError("页面运行错误：" + "；".join(errors))
        # 签名由项目提供，例如取整到相同精度的相机矩阵与动作时刻。
        if signature is not None:
            signature = json.dumps(signature, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with Image.open(io.BytesIO(png)) as source:
            return source.convert("RGB"), signature
    finally:
        context.close()


def reference_panel(path, viewport, box):
    with Image.open(path) as source:
        source = source.convert("RGB")
        if source.size == tuple(viewport):
            return source.crop(box)
        if source.size == (box[2] - box[0], box[3] - box[1]):
            return source
        raise ValueError("参考图需要预先配准为整个视口，或裁成完全相同的局部尺寸。")


def write_sheet(path, panels, order):
    gap = 8
    w, h = panels[0].size
    sheet = Image.new("RGB", ((w + gap) * len(panels) - gap, h), "#e9e5de")
    for i, image in enumerate(panels):
        sheet.paste(image, (i * (w + gap), 0))
    metadata = PngImagePlugin.PngInfo()
    metadata.add_itxt("PanelOrder", order)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        sheet.save(temp_path, format="PNG", pnginfo=metadata)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, help="修改前的页面 URL 或 HTML 路径")
    parser.add_argument("--after", required=True, help="候选页面 URL 或 HTML 路径")
    parser.add_argument("--ready", required=True, help="实际渲染完成时才可见的 CSS 选择器")
    parser.add_argument("--output", required=True, type=Path, help="写入的并排 PNG 文件")
    parser.add_argument("--reference", type=Path, help="已配准的参考图")
    parser.add_argument("--viewport", nargs=2, type=int, default=(960, 720), metavar=("宽", "高"))
    parser.add_argument("--crop", nargs=4, type=int, metavar=("左", "上", "宽", "高"))
    parser.add_argument("--prepare", type=Path, help="受信任的项目 Python 文件，提供 prepare(page, view, seconds)")
    parser.add_argument("--view", help="传给项目的机位名")
    parser.add_argument("--time", type=float, help="传给项目的动画时刻，单位为秒")
    parser.add_argument("--hide", action="append", default=[], help="拍摄时隐藏的界面选择器，可重复")
    parser.add_argument("--channel", help="已安装的 Chromium 浏览器通道，例如 chrome 或 msedge")
    args = parser.parse_args()
    w, h = args.viewport
    x, y, cw, ch = args.crop or (0, 0, w, h)
    if min(w, h, cw, ch) <= 0 or min(x, y) < 0 or x + cw > w or y + ch > h:
        parser.error("视口和裁框需要有效，裁框应落在视口内。")
    if args.time is not None and (not math.isfinite(args.time) or args.time < 0):
        parser.error("动画时刻应为非负的有限秒数。")
    if (args.view is not None or args.time is not None) and not args.prepare:
        parser.error("自定义机位或时刻需要 --prepare 适配函数。")
    if args.output.suffix.lower() != ".png" or (args.reference and args.output.resolve() == args.reference.resolve()):
        parser.error("输出须为独立的 PNG 文件。")

    box = (x, y, x + cw, y + ch)
    panels = [reference_panel(args.reference, args.viewport, box)] if args.reference else []
    urls = [page_url(value) for value in (args.before, args.after)]
    prepare = None
    if args.prepare:
        prepare = run_path(str(args.prepare)).get("prepare")
        if not callable(prepare):
            parser.error("适配文件需提供 prepare(page, view, seconds)。")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        try:
            before, base_state = capture(browser, urls[0], args, prepare)
            after, new_state = capture(browser, urls[1], args, prepare)
        finally:
            browser.close()
    if base_state != new_state:
        raise ValueError("两次拍摄的机位或状态签名不同，请检查适配函数。")
    before, after = before.crop(box), after.crop(box)
    panels.extend([before, after])
    order = "、".join((["参考"] if args.reference else []) + ["基线", "候选"])
    write_sheet(args.output, panels, order)
    delta_box = ImageChops.difference(before, after).getbbox()
    print(f"{args.output} ｜ 从左到右：{order} ｜ 每幅 {cw}×{ch}")
    print("机位与状态签名一致" if base_state is not None else "机位与动作需结合截图核对")
    print(f"裁框内像素变化范围：{delta_box}" if delta_box else "基线和候选在裁框内逐像素一致")


if __name__ == "__main__":
    main()
