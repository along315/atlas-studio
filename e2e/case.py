"""录制内容创作工作室从输入简报、配图中断到恢复和核对执行记录的全过程。"""

from collections.abc import Callable

from playwright.sync_api import Page, expect


def run(page: Page, shot: Callable[[str], None]) -> None:
    """在已登录的 Page 上操作本次新稿，通过 shot(str) 保存概要和结果，无返回值。

    离线模式未启用、未出现预期业务状态或配图缺失时抛 AssertionError；
    操作超时抛 Playwright TimeoutError，截图回调异常原样传递。
    """
    expect(page.get_by_role("heading", name="创作台", exact=True)).to_be_visible()
    # 故障演练必须走产品公开的离线选项，防止将测试报错写入真实供应商链路。
    expect(page.get_by_text("离线模式", exact=True)).to_be_visible()
    page.get_by_role("button", name="新建稿件").click()
    page.wait_for_timeout(900)
    brief = page.locator("#studio-brief")
    brief.press_sequentially("为第一次出行的客户写一篇远行服务包使用指南", delay=75)
    page.get_by_text("温暖", exact=True).click()
    page.get_by_label("配图数量").select_option("2")
    page.wait_for_timeout(1_100)
    shot("overview")

    page.get_by_text("生成选项", exact=True).click()
    page.get_by_label("模拟配图失败").check()
    page.wait_for_timeout(1_200)
    page.get_by_role("button", name="开始创作").click()
    status = page.locator(".studio-stage .badge")
    expect(status).to_have_text("已失败", timeout=30_000)
    expect(page.locator(".studio-story .studio-body")).not_to_be_empty()
    page.wait_for_timeout(1_800)

    # 保留失败前的正文和版本，用它们判断断点恢复是否错误地重跑了新稿。
    body = page.locator(".studio-story .studio-body").inner_text()
    version = page.locator(".studio-output .eyebrow").inner_text()
    page.get_by_role("button", name="恢复创作").click()
    expect(status).to_have_text("已完成", timeout=30_000)
    expect(page.locator(".studio-story .studio-body")).to_have_text(body)
    expect(page.locator(".studio-output .eyebrow")).to_have_text(version)
    expect(page.locator(".studio-images figure")).to_have_count(2)
    expect(page.locator(".studio-story .cover")).to_have_js_property("complete", True)
    expect(page.locator(".studio-story .cover")).not_to_have_js_property("naturalWidth", 0)
    page.get_by_text("生成选项", exact=True).click()
    page.wait_for_timeout(1_500)
    shot("result")

    page.get_by_role("button", name="运行明细").click()
    expect(page.locator(".studio-output .timeline li").first).to_be_visible()
    page.wait_for_timeout(1_800)
    page.get_by_role("button", name="稿件预览").click()
    page.locator(".studio-gallery").scroll_into_view_if_needed()
    page.wait_for_timeout(1_000)
    page.locator(".studio-zoom").first.click()
    expect(page.get_by_role("dialog", name="配图预览")).to_be_visible()
    page.wait_for_timeout(1_700)
    page.get_by_role("button", name="关闭预览").click()
    page.wait_for_timeout(800)
