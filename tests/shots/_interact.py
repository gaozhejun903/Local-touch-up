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

        # ===== 第一梯队交互：缩放/平移、撤销/重做、版本删除、按住看原图 =====
        def holder_box():
            return page.evaluate("(() => { const r = document.querySelector('#imageHolder').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")

        def pct_value():
            return int(page.inner_text("#zoomPct").replace("%", ""))

        def mask_pixels():
            return page.evaluate("""() => { const c = document.querySelector('#maskCanvas'); const d = c.getContext('2d').getImageData(0,0,c.width,c.height).data; let n=0; for (let i=3;i<d.length;i+=4) if (d[i]>0) n++; return n; }""")

        page.goto(URL + "?preview=1&state=empty")
        page.wait_for_timeout(600)
        check("新会话撤销按钮初始禁用", page.is_disabled("#btnUndo") and page.is_disabled("#btnRedo"))
        page.click("#btnPick")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        check("换图后撤销栈清空", page.is_disabled("#btnUndo") and page.is_disabled("#btnRedo"))
        page.fill("#descInput", "右下角偏色")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)

        hb = holder_box()
        fit_pct = pct_value()
        check("缩放 HUD 随图片可见", page.evaluate("!document.querySelector('#zoomHud').hidden"))
        check("适应时百分比等于显示尺寸/原图宽", abs(fit_pct - round(hb[2] / 1600 * 100)) <= 1, f"{fit_pct}% vs {hb[2]:.0f}px")

        # 滚轮以光标为中心放大
        ax = hb[0] + hb[2] * 0.6
        ay = hb[1] + hb[3] * 0.6
        page.mouse.move(ax, ay)
        page.mouse.wheel(0, -260)
        page.wait_for_timeout(200)
        hb_zoom = holder_box()
        zoom_pct = pct_value()
        check("滚轮放大后百分比上升", zoom_pct > fit_pct, f"{fit_pct}% -> {zoom_pct}%")
        check("放大后百分比与显示尺寸一致", abs(zoom_pct - round(hb_zoom[2] / 1600 * 100)) <= 1, f"{zoom_pct}% vs {hb_zoom[2]:.0f}px")
        nax = hb_zoom[0] + hb_zoom[2] * 0.6
        nay = hb_zoom[1] + hb_zoom[3] * 0.6
        check("滚轮以光标为中心缩放", abs(nax - ax) < 4 and abs(nay - ay) < 4, f"({ax:.0f},{ay:.0f}) -> ({nax:.0f},{nay:.0f})")

        # Ctrl + 滚轮：同样以鼠标所在位置为锚点放大
        page.keyboard.down("Control")
        page.mouse.move(ax, ay)
        page.mouse.wheel(0, -180)
        page.keyboard.up("Control")
        page.wait_for_timeout(200)
        hb_ctrl = holder_box()
        ctrl_pct = pct_value()
        cax = hb_ctrl[0] + hb_ctrl[2] * 0.6
        cay = hb_ctrl[1] + hb_ctrl[3] * 0.6
        check("Ctrl+滚轮放大", ctrl_pct > zoom_pct, f"{zoom_pct}% -> {ctrl_pct}%")
        check("Ctrl+滚轮以鼠标位置为锚点", abs(cax - ax) < 4 and abs(cay - ay) < 4, f"({ax:.0f},{ay:.0f}) -> ({cax:.0f},{cay:.0f})")
        zoom_pct = ctrl_pct

        # Alt + 滚轮：左右平移视图，不改变缩放
        hp0 = holder_box()
        page.mouse.move(ax, ay)
        page.keyboard.down("Alt")
        page.mouse.wheel(0, 120)
        page.keyboard.up("Alt")
        page.wait_for_timeout(120)
        hp1 = holder_box()
        check("Alt+滚轮左右平移且缩放不变",
              abs((hp1[0] - hp0[0]) + 120) < 6 and abs(hp1[1] - hp0[1]) < 1 and pct_value() == ctrl_pct,
              f"dx={hp1[0]-hp0[0]:.0f} dy={hp1[1]-hp0[1]:.0f} pct={pct_value()}")

        # 空格 + 左键拖动平移
        before_pan = holder_box()
        pcx = before_pan[0] + before_pan[2] * 0.5
        pcy = before_pan[1] + before_pan[3] * 0.5
        page.mouse.move(pcx, pcy)
        page.keyboard.down("Space")
        page.wait_for_timeout(80)
        check("按住空格进入平移光标态", page.evaluate("document.body.classList.contains('space-down')"))
        page.mouse.down()
        page.mouse.move(pcx + 40, pcy + 24, steps=5)
        page.mouse.up()
        page.keyboard.up("Space")
        page.wait_for_timeout(120)
        after_pan = holder_box()
        check("空格拖动平移画布", abs((after_pan[0] - before_pan[0]) - 40) < 5 and abs((after_pan[1] - before_pan[1]) - 24) < 5,
              f"dx={after_pan[0]-before_pan[0]:.0f} dy={after_pan[1]-before_pan[1]:.0f}")
        check("平移不改变缩放", pct_value() == zoom_pct, pct_value())
        check("平移后退出平移光标态", not page.evaluate("document.body.classList.contains('space-down')"))

        # 双击 1:1 与适应
        page.click("#btnFit")
        page.wait_for_timeout(100)
        check("点击适应回到适应比例", pct_value() == fit_pct, pct_value())
        # 从适应比例用 Ctrl+滚轮在偏离中心处放大，鼠标下的那一点保持不动
        hb = holder_box()
        fx = hb[0] + hb[2] * 0.3
        fy = hb[1] + hb[3] * 0.7
        page.mouse.move(fx, fy)
        page.keyboard.down("Control")
        for _ in range(2):
            page.mouse.wheel(0, -160)
            page.wait_for_timeout(60)
        page.keyboard.up("Control")
        page.wait_for_timeout(200)
        hbc = holder_box()
        check("适应比例下 Ctrl+滚轮放大且鼠标点不动",
              pct_value() > fit_pct and abs(hbc[0] + hbc[2] * 0.3 - fx) < 4 and abs(hbc[1] + hbc[3] * 0.7 - fy) < 4,
              f"({fx:.0f},{fy:.0f}) -> ({hbc[0] + hbc[2] * 0.3:.0f},{hbc[1] + hbc[3] * 0.7:.0f})")
        page.click("#btnFit")
        page.wait_for_timeout(100)
        hb = holder_box()
        page.mouse.dblclick(hb[0] + hb[2] * 0.5, hb[1] + hb[3] * 0.5)
        page.wait_for_timeout(200)
        hb1 = holder_box()
        check("双击画布切到 1:1（100% 真实像素）", pct_value() == 100 and abs(hb1[2] - 1600) < 2, f"{pct_value()}% w={hb1[2]:.0f}")
        sv = page.evaluate("(() => { const r = document.querySelector('#stageView').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        page.mouse.dblclick(sv[0] + sv[2] * 0.5, sv[1] + sv[3] * 0.5)
        page.wait_for_timeout(200)
        check("再次双击回到适应", pct_value() == fit_pct, pct_value())

        # HUD 按钮
        page.click("#btnZoomIn")
        page.wait_for_timeout(100)
        check("HUD + 放大", pct_value() > fit_pct, pct_value())
        page.click("#btnZoomOut")
        page.wait_for_timeout(100)
        check("HUD − 缩小回适应比例", pct_value() == fit_pct, pct_value())
        page.click("#btnFit")
        page.wait_for_timeout(100)

        # 放大到约 200% 并平移后再用画笔，落点必须在屏幕对应位置
        hb = holder_box()
        page.mouse.move(hb[0] + hb[2] * 0.5, hb[1] + hb[3] * 0.5)
        for _ in range(4):
            page.mouse.wheel(0, -220)
            page.wait_for_timeout(60)
        page.wait_for_timeout(150)
        zoomed_pct = pct_value()
        check("连续滚轮放大到 150% 以上", zoomed_pct >= 150, zoomed_pct)
        sv = page.evaluate("(() => { const r = document.querySelector('#stageView').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        scx = sv[0] + sv[2] * 0.5
        scy = sv[1] + sv[3] * 0.5
        page.mouse.move(scx, scy)
        page.keyboard.down("Space")
        page.mouse.down()
        page.mouse.move(scx - 70, scy - 46, steps=4)
        page.mouse.up()
        page.keyboard.up("Space")
        page.wait_for_timeout(100)
        page.click(".tool-btn[data-tool='brush']")
        page.mouse.move(scx, scy)
        page.mouse.down()
        page.mouse.move(scx + 24, scy + 10, steps=6)
        page.mouse.up()
        page.wait_for_timeout(150)
        hit = page.evaluate("""([sx, sy]) => {
            const c = document.querySelector('#maskCanvas');
            const r = c.getBoundingClientRect();
            const u = (sx - r.left) / r.width, v = (sy - r.top) / r.height;
            const px = Math.round(u * c.width), py = Math.round(v * c.height);
            if (px < 0 || py < 0 || px >= c.width || py >= c.height) return { in: false, alpha: 0 };
            const d = c.getContext('2d').getImageData(px, py, 1, 1).data;
            return { in: true, alpha: d[3], u: u, v: v };
        }""", [scx, scy])
        check("缩放平移后画笔落在屏幕对应像素", hit["in"] and hit["alpha"] > 0, hit)
        check("平移后画笔未把图拖出视口", abs(holder_box()[0] + holder_box()[2] / 2 - (sv[0] + sv[2] / 2)) < 120)

        # 撤销 / 重做：清除蒙版 -> 恢复 -> 重做 -> 恢复
        stroke_px = mask_pixels()
        page.click("#btnClearMask")
        page.wait_for_timeout(120)
        check("清除蒙版后画布为空", mask_pixels() == 0)
        page.keyboard.press("Control+z")
        page.wait_for_timeout(180)
        restored_px = mask_pixels()
        check("Ctrl+Z 恢复被清除的蒙版", restored_px > 500 and abs(restored_px - stroke_px) < 50, f"{stroke_px} -> {restored_px}")
        check("撤销后重做按钮可用", not page.is_disabled("#btnRedo"))
        page.keyboard.press("Control+y")
        page.wait_for_timeout(180)
        check("Ctrl+Y 重做清除蒙版", mask_pixels() == 0)
        page.keyboard.press("Control+z")
        page.wait_for_timeout(180)
        check("再次 Ctrl+Z 恢复蒙版", mask_pixels() > 500)

        # 生成后撤销回 confirm、重做回 result
        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        check("生成后 result 且历史 2 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 2)
        page.keyboard.press("Control+z")
        page.wait_for_timeout(220)
        check("生成后 Ctrl+Z 回到 confirm", state() == "confirm", state())
        check("撤销生成后蒙版仍在", mask_pixels() > 500)
        check("撤销生成后历史回退为 1 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 1)
        page.keyboard.press("Control+Shift+z")
        page.wait_for_timeout(220)
        check("Ctrl+Shift+Z 重做回 result", state() == "result", state())
        check("重做后历史恢复 2 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 2)

        # 按住反斜杠看原图
        page.wait_for_timeout(120)
        pct_before_peek = pct_value()
        check("result 态对比层可见", page.evaluate("!document.querySelector('#compareLayer').hidden"))
        page.keyboard.down("\\")
        page.wait_for_timeout(150)
        peek = page.evaluate("({ hidden: document.querySelector('#compareLayer').hidden, cls: document.body.classList.contains('peeking'), display: getComputedStyle(document.querySelector('#compareLayer')).display })")
        check("按住反斜杠隐藏对比层看原图", peek["hidden"] and peek["cls"] and peek["display"] == "none", peek)
        check("按住看原图不改变缩放", pct_value() == pct_before_peek, f"{pct_before_peek} -> {pct_value()}")
        page.keyboard.up("\\")
        page.wait_for_timeout(150)
        check("松开反斜杠恢复修复后画面", page.evaluate("!document.querySelector('#compareLayer').hidden && !document.body.classList.contains('peeking')"))

        # 版本删除：删当前 result 版本 -> 回退到 parent（基准）并回 describe
        page.hover("#historyList li:nth-child(2)")
        page.wait_for_timeout(120)
        del_op = page.evaluate("getComputedStyle(document.querySelector('#historyList li:nth-child(2) .h-del')).opacity")
        check("版本删除按钮可发现（hover 可见）", float(del_op) > 0.5, del_op)
        page.click("#historyList li:nth-child(2) .h-del")
        page.wait_for_timeout(220)
        check("删除版本后胶片条减少为 1 条", page.evaluate("document.querySelectorAll('#historyList li').length") == 1)
        check("删除当前 result 版本回退到 describe", state() == "describe", state())
        check("回退后基准原图仍在", page.inner_text("#photoName") == "sample.jpg")
        check("基准版本没有删除按钮", page.locator("#historyList li .h-del").count() == 0)
        if not page.is_disabled("#btnUndo"):
            page.keyboard.press("Control+z")
            page.wait_for_timeout(180)
        check("撤销不会复活已删版本", page.evaluate("document.querySelectorAll('#historyList li').length") == 1)

        bundle = page.evaluate("""() => {
            const ids = ['topbar','workspace'];
            return { font: getComputedStyle(document.body).fontFamily, hasAmbient: document.querySelector('#ambient').classList.contains('on') };
        }""")
        print("meta:", bundle)

        # ===== 修复图层（新开会话，独立走一遍，避免影响既有版本数量断言） =====
        page.goto(URL + "?preview=1&state=empty")
        page.wait_for_timeout(600)
        check("图层会话初始 empty", state() == "empty")
        page.click("#btnPick")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        check("图层会话原图行显示只读",
              page.evaluate("(document.querySelector('#historyList li:first-child .h-sub')||{}).textContent") == "只读"
              and "原图只读" in page.evaluate("document.querySelector('#historyList li:first-child').title"),
              page.evaluate("document.querySelector('#historyList li:first-child').title"))
        page.fill("#descInput", "右下角这块颜色溢出了，边缘发绿")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)
        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        page.wait_for_function("document.querySelectorAll('#layersList .layer-item').length === 1", timeout=3000)

        def layers_count():
            return page.evaluate("document.querySelectorAll('#layersList .layer-item').length")

        def history_count():
            return page.evaluate("document.querySelectorAll('#historyList li').length")

        def toast_text():
            return page.evaluate("Array.from(document.querySelectorAll('.toast')).map(t => t.textContent).join('|')")

        layers_block = page.evaluate("!document.querySelector('#layersBlock').hidden")
        layer_qa = page.inner_text("#layersList .layer-item .layer-meta")
        check("生成后图层面板可见且 1 行", layers_block and layers_count() == 1, f"block={layers_block} rows={layers_count()}")
        check("图层行显示自检文案", ("接缝" in layer_qa and "纹理" in layer_qa and "3.20" in layer_qa and "1.05" in layer_qa), layer_qa)
        check("图层行有复选框与按钮", page.evaluate("""() => {
            const li = document.querySelector('#layersList .layer-item');
            return !!(li && li.dataset.editId && li.querySelector('.layer-toggle') && li.querySelector('.layer-regen') && li.querySelector('.layer-del'));
        }"""))
        base_versions = history_count()
        check("生成后版本数 2", base_versions == 2, base_versions)

        # 取消勾选 -> 新版本 + toast + 复选框未选中
        page.click("#layersList .layer-item .layer-toggle")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === 3", timeout=3000)
        page.wait_for_function("document.querySelector('#layersList .layer-toggle') && !document.querySelector('#layersList .layer-toggle').disabled", timeout=3000)
        check("取消勾选后历史出现重新合成版本",
              page.evaluate("Array.from(document.querySelectorAll('#historyList li .h-label')).some(e => e.textContent === '重新合成')"))
        check("取消勾选后 toast 已重新合成", "已重新合成" in toast_text(), toast_text())
        check("取消勾选后复选框未选中", page.evaluate("document.querySelector('#layersList .layer-toggle').checked") is False)
        check("取消勾选后自检显示已关闭", "已关闭" in page.inner_text("#layersList .layer-item .layer-meta"), page.inner_text("#layersList .layer-item .layer-meta"))

        # 重新勾选 -> 版本再 +1
        page.click("#layersList .layer-item .layer-toggle")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === 4", timeout=3000)
        page.wait_for_function("document.querySelector('#layersList .layer-toggle') && !document.querySelector('#layersList .layer-toggle').disabled", timeout=3000)
        check("重新勾选后版本 +1", history_count() == 4, history_count())
        check("重新勾选后复选框选中", page.evaluate("document.querySelector('#layersList .layer-toggle').checked"))
        check("重新勾选后自检恢复", "接缝" in page.inner_text("#layersList .layer-item .layer-meta"), page.inner_text("#layersList .layer-item .layer-meta"))

        # 重生成 -> 回到 result、版本 +1、toast
        page.click("#layersList .layer-item .layer-regen")
        page.wait_for_function("document.body.dataset.state === 'result' && document.querySelectorAll('#historyList li').length === 5", timeout=5000)
        page.wait_for_function("document.querySelector('#layersList .layer-toggle') && !document.querySelector('#layersList .layer-toggle').disabled", timeout=3000)
        check("重生成后回到 result 且版本 +1", state() == "result" and history_count() == 5, f"state={state()} n={history_count()}")
        check("重生成后 toast 已重生成该区域", "已重生成该区域" in toast_text(), toast_text())
        check("重生成后图层仍 1 行", layers_count() == 1, layers_count())

        # 删除 -> 面板隐藏、版本 +1
        page.click("#layersList .layer-item .layer-del")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === 6", timeout=5000)
        page.wait_for_function("document.querySelector('#layersBlock').hidden === true", timeout=3000)
        page.wait_for_function("Array.from(document.querySelectorAll('.toast')).some(t => t.textContent.includes('已删除该层并重新合成'))", timeout=3000)
        check("删除后面板隐藏", page.evaluate("document.querySelector('#layersBlock').hidden") and layers_count() == 0, layers_count())
        check("删除后 toast 已删除该层并重新合成", "已删除该层并重新合成" in toast_text(), toast_text())
        check("删除后版本 +1", history_count() == 6, history_count())

        # 再生成一条，然后继续修下一处，用默认相同 bbox 再生成 -> 重叠提示 + 2 行
        page.click("#btnNextFix")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        page.fill("#descInput", "右下角这块颜色溢出了")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)
        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        page.wait_for_function("document.querySelectorAll('#layersList .layer-item').length === 1", timeout=3000)
        check("重新生成一条后图层 1 行", layers_count() == 1 and history_count() == 7, f"rows={layers_count()} n={history_count()}")

        page.click("#btnNextFix")
        page.wait_for_function("document.body.dataset.state === 'describe'")
        page.fill("#descInput", "右下角这块颜色还是不对")
        page.click("#btnAnalyze")
        page.wait_for_function("document.body.dataset.state === 'confirm'", timeout=5000)
        page.click("#btnGenerate")
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=5000)
        page.wait_for_function("document.querySelectorAll('#layersList .layer-item').length === 2", timeout=3000)
        page.wait_for_function("Array.from(document.querySelectorAll('.toast')).some(t => t.textContent.includes('重叠'))", timeout=3000)
        ov_toast = toast_text()
        check("重叠生成出现含重叠的 toast", "重叠" in ov_toast and "100%" in ov_toast, ov_toast)
        check("重叠生成后图层面板 2 行", layers_count() == 2 and page.evaluate("!document.querySelector('#layersBlock').hidden"), layers_count())
        second_meta = page.inner_text("#layersList .layer-item:nth-child(2) .layer-meta")
        check("第二层显示与前一层的重叠信息", "重叠" in second_meta and "100%" in second_meta, second_meta)
        check("原图行仍显示只读",
              page.evaluate("document.querySelector('#historyList li:first-child .h-sub').textContent") == "只读"
              and "原图只读" in page.evaluate("document.querySelector('#historyList li:first-child').title"))
        page.wait_for_function("document.querySelector('#layersList .layer-toggle') && !document.querySelector('#layersList .layer-toggle').disabled", timeout=3000)

        # 回归：点图层开关后再 Ctrl+Z 回退，图层列表/自检必须与画面一致；从该状态再点开关应保留另一层
        before_undo = history_count()
        page.click("#layersList .layer-item:nth-child(1) .layer-toggle")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === " + str(before_undo + 1), timeout=3000)
        page.wait_for_function("document.querySelector('#layersList .layer-item:nth-child(1) .layer-toggle') && !document.querySelector('#layersList .layer-item:nth-child(1) .layer-toggle').disabled", timeout=3000)
        toggled_state = page.evaluate("Array.from(document.querySelectorAll('#layersList .layer-toggle')).map(c => c.checked)")
        check("取消第一层后第二层保持勾选", toggled_state == [False, True], str(toggled_state))

        page.keyboard.press("Control+z")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === " + str(before_undo), timeout=3000)
        page.wait_for_function("document.body.dataset.state === 'result'", timeout=3000)
        page.wait_for_function("""() => {
            const cs = Array.from(document.querySelectorAll('#layersList .layer-toggle'));
            return cs.length === 2 && cs.every(c => c.checked && !c.disabled);
        }""", timeout=3000)
        undo_state = page.evaluate("Array.from(document.querySelectorAll('#layersList .layer-toggle')).map(c => c.checked)")
        undo_qa = page.inner_text("#layersList .layer-item:nth-child(2) .layer-meta")
        check("Ctrl+Z 后图层列表与画面一致（两层都恢复勾选）", undo_state == [True, True], str(undo_state))
        check("Ctrl+Z 后第二层自检不是已关闭", "已关闭" not in undo_qa and "接缝" in undo_qa, undo_qa)

        page.click("#layersList .layer-item:nth-child(1) .layer-toggle")
        page.wait_for_function("document.querySelectorAll('#historyList li').length === " + str(before_undo + 1), timeout=3000)
        page.wait_for_function("document.querySelector('#layersList .layer-item:nth-child(1) .layer-toggle') && !document.querySelector('#layersList .layer-item:nth-child(1) .layer-toggle').disabled", timeout=3000)
        redo_state = page.evaluate("Array.from(document.querySelectorAll('#layersList .layer-toggle')).map(c => c.checked)")
        redo_qa = page.inner_text("#layersList .layer-item:nth-child(2) .layer-meta")
        check("撤销后再取消第一层：第二层仍勾选且自检正常", redo_state == [False, True] and "已关闭" not in redo_qa, str(redo_state) + " | " + redo_qa)

        browser.close()

    for e in errors:
        print("ERR", e)
    print(f"failed={len(failed)} errors={len(errors)}")
    return 1 if (failed or errors) else 0


if __name__ == "__main__":
    sys.exit(main())
