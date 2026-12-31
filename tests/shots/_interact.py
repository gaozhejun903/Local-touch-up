"""前端交互链路核验（浏览器 MockBridge）：python tests/shots/_interact.py"""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

INDEX = Path(__file__).resolve().parents[2] / "app" / "web" / "index.html"
URL = INDEX.as_uri()


def main() -> int:
    errors, failed = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("console", lambda m: errors.append(("console", m.text)) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(("pageerror", str(e))))

        def state():
            return page.evaluate("document.body.dataset.state")

        def check(name, cond, extra=""):
            print(("PASS " if cond else "FAIL ") + name + ((" | " + str(extra)) if extra else ""))
            if not cond:
                failed.append(name)

        page.goto(URL + "?preview=1&state=empty")
        page.wait_for_timeout(700)
        check("初始 empty", state() == "empty")

        page.click("#btnPick")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        check("选图后进入 describe", True)
        check("文件名显示", page.inner_text("#photoName") == "sample.jpg", page.inner_text("#photoName"))
        check("照片可见", page.evaluate("document.querySelector('#imageHolder').getBoundingClientRect().width") > 200)

        page.fill("#descInput", "右下角这块颜色溢出了，边缘发绿")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)
        check("分析后进入 confirm", True)
        check("问题标签", page.inner_text("#issueTag") == "色块溢出", page.inner_text("#issueTag"))
        check("修复指令已填充", len(page.input_value("#instrInput")) > 20)
        mask_px = page.evaluate("""() => { const c = document.querySelector('#maskCanvas'); const d = c.getContext('2d').getImageData(0,0,c.width,c.height).data; let n=0; for (let i=3;i<d.length;i+=4) if (d[i]>0) n++; return n; }""")
        check("蒙版画布非空", mask_px > 500, mask_px)

        page.evaluate("document.querySelector('#featherRange').value='0.02'; document.querySelector('#featherRange').dispatchEvent(new Event('input'))")
        check("边缘过渡数值联动", page.inner_text("#featherOut") == "0.020", page.inner_text("#featherOut"))

        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        check("生成后进入 result", True)
        check("对比层可见", page.evaluate("!document.querySelector('#compareLayer').hidden"))
        check("历史版本 2 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 2)

        clip_before = page.evaluate("document.querySelector('#beforeImg').style.clipPath")
        box = page.evaluate("(() => { const r = document.querySelector('#imageHolder').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        page.mouse.move(box[0] + box[2] * 0.6, box[1] + box[3] * 0.5)
        page.mouse.down()
        page.mouse.move(box[0] + box[2] * 0.3, box[1] + box[3] * 0.5, steps=6)
        page.mouse.up()
        clip_after = page.evaluate("document.querySelector('#beforeImg').style.clipPath")
        check("对比滑杆可拖动", clip_before != clip_after, clip_before + " -> " + clip_after)

        page.click("#btnExport")
        page.wait_for_timeout(400)
        check("导出出现 toast", page.evaluate("document.querySelectorAll('.toast').length") >= 1)

        page.click("#btnNextFix")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        check("继续修下一处回到 describe", True)
        check("继续修后历史仍 2 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 2)

        # 确认态下框选与画笔：先在 describe 框选 hint，再分析，再到 confirm 画笔
        b2 = page.evaluate("(() => { const r = document.querySelector('#imageHolder').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        page.mouse.move(b2[0] + b2[2] * 0.1, b2[1] + b2[3] * 0.1)
        page.mouse.down()
        page.mouse.move(b2[0] + b2[2] * 0.4, b2[1] + b2[3] * 0.4, steps=5)
        page.mouse.up()
        check("describe 框选提示出现", page.evaluate("!document.querySelector('#hintChip').hidden"))
        page.fill("#descInput", "左上角偏色")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)
        page.click(".tool-btn[data-tool='brush']")
        b3 = page.evaluate("(() => { const r = document.querySelector('#imageHolder').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        page.mouse.move(b3[0] + b3[2] * 0.2, b3[1] + b3[3] * 0.7)
        page.mouse.down()
        page.mouse.move(b3[0] + b3[2] * 0.35, b3[1] + b3[3] * 0.75, steps=8)
        page.mouse.up()
        page.click(".tool-btn[data-tool='erase']")
        page.mouse.move(b3[0] + b3[2] * 0.25, b3[1] + b3[3] * 0.72)
        page.mouse.down()
        page.mouse.move(b3[0] + b3[2] * 0.28, b3[1] + b3[3] * 0.73, steps=4)
        page.mouse.up()
        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        check("框选+画笔+橡皮后仍能生成", True)

        # 设置弹窗
        page.click("#btnSettings")
        page.wait_for_timeout(200)
        check("设置弹窗打开", page.evaluate("!document.querySelector('#settingsModal').hidden"))
        page.fill("#cfgBase", "https://relay.example.com/v1")
        page.fill("#cfgKey", "sk-test")
        page.click("#btnFetchModels")
        page.wait_for_timeout(300)
        check("自动获取模型填充视觉候选", page.evaluate("document.querySelectorAll('#chatModelList option').length") > 0)
        check("图像模型候选含 gpt-image-1", page.evaluate("Array.from(document.querySelectorAll('#imageModelList option')).some(o => o.value === 'gpt-image-1')"))
        check("获取状态提示已获取", "已获取" in page.inner_text("#fetchResult"), page.inner_text("#fetchResult"))
        page.click("#btnTest")
        page.wait_for_timeout(300)
        check("测试连接有结果", len(page.inner_text("#testResult")) > 0, page.inner_text("#testResult"))
        check("设置里已无演示模式选项", page.locator("#cfgMode").count() == 0)
        page.click("#btnSaveCfg")
        page.wait_for_timeout(300)
        check("保存后弹窗关闭", page.evaluate("document.querySelector('#settingsModal').hidden"))
        check("状态胶囊为已连接", page.inner_text("#modeText") == "已连接", page.inner_text("#modeText"))
        check("JPEG 质量默认禁用", page.evaluate("document.querySelector('#exportQuality').disabled"))

        bundle = page.evaluate("""() => {
            const ids = ['topbar','workspace'];
            return { font: getComputedStyle(document.body).fontFamily, hasAmbient: document.querySelector('#ambient').classList.contains('on') };
        }""")
        print("meta:", bundle)
        browser.close()

    for e in errors:
        print("ERR", e)
    print(f"failed={len(failed)} errors={len(errors)}")
    return 1 if (failed or errors) else 0


if __name__ == "__main__":
    sys.exit(main())
