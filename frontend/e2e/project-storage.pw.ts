import { expect, test } from "@playwright/test";

test("project creation freely chooses storage on desktop and mobile", async ({ page }) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  const created: Record<string, string>[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const storage = (path: string) => ({
    default_root: "D:\\HexaGraphProjects", path,
    parent: path === "D:\\" ? null : "D:\\", roots: ["D:\\"],
    directories: path === "D:\\" ? [
      { name: "Projects", path: "D:\\Projects" },
      { name: "Source", path: "D:\\Source" },
    ] : [],
    selectable: true,
    reason: "",
    truncated: false,
  });
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname === "/api/project-storage") return route.fulfill({ json: storage(url.searchParams.get("path") || "D:\\") });
    if (url.pathname === "/api/projects" && route.request().method() === "POST") {
      created.push(route.request().postDataJSON());
      return route.fulfill({ json: { id: "chosen-project", name: "Community Activity" } });
    }
    if (url.pathname === "/api/projects") return route.fulfill({ json: [] });
    if (url.pathname === "/api/runs") return route.fulfill({ json: [] });
    return route.fulfill({ json: { items: [] } });
  });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/projects/new");
    const form = page.getByRole("dialog", { name: "创建项目", exact: true });
    const directory = form.getByLabel("本地保存位置");
    await expect(directory).toHaveValue("D:\\HexaGraphProjects", { timeout: 30000 });
    await form.getByLabel("项目名", { exact: true }).fill("Community Activity");
    await form.getByLabel("英文缩写").fill("CA");
    await form.getByRole("button", { name: "选择保存文件夹" }).click();
    const picker = page.getByRole("dialog", { name: "选择本地保存位置" });
    await picker.getByRole("button", { name: "Source", exact: true }).click();
    await expect(picker.getByLabel("浏览路径")).toHaveValue("D:\\Source");
    await expect(picker.getByRole("button", { name: "选择此文件夹" })).toBeEnabled();
    await picker.getByRole("button", { name: "选择此文件夹" }).click();
    await expect(directory).toHaveValue("D:\\Source");
    await form.getByRole("button", { name: "选择保存文件夹" }).click();
    await picker.getByRole("button", { name: "上一级" }).click();
    await picker.getByRole("button", { name: "Projects", exact: true }).click();
    await expect(picker.getByLabel("浏览路径")).toHaveValue("D:\\Projects");
    await page.screenshot({ path: `../.tmp-shots/storage-picker-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await picker.getByRole("button", { name: "选择此文件夹" }).click();
    await expect(directory).toHaveValue("D:\\Projects");
    await form.getByRole("button", { name: "选择保存文件夹" }).click();
    await expect(picker).toBeVisible();
    await picker.getByLabel("浏览路径").focus();
    await page.keyboard.press("Escape");
    await expect(picker).not.toBeVisible();
    await expect(form).toBeVisible();
    await expect(directory).toHaveValue("D:\\Projects");
    await page.screenshot({ path: `../.tmp-shots/storage-create-${width}.png`, fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await form.getByRole("button", { name: "创建项目", exact: true }).click();
    await expect(page).toHaveURL(/\/projects\/chosen-project$/);
    expect(created.at(-1)).toEqual({ name: "Community Activity", abbreviation: "CA", storage_directory: "D:\\Projects" });
  }
  expect(errors).toEqual([]);
});
