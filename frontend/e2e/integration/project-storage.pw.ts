import { expect, test } from "@playwright/test";

test.beforeEach(async ({ request }) => {
  const reset = await request.post("/api/e2e/reset-scripted");
  expect(reset.ok()).toBeTruthy();
});

test("creates an independent project in a user-selected external directory", async ({ page, request }) => {
  test.setTimeout(120000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const storageResponse = await request.get("/api/project-storage");
  expect(storageResponse.ok()).toBe(true);
  const storage = await storageResponse.json();
  const separator = storage.default_root.includes("\\") ? "\\" : "/";
  const selected = storage.default_root.slice(0, storage.default_root.lastIndexOf(separator)) + separator + "chosen-projects";
  await page.goto("/projects/new");
  const form = page.getByRole("dialog", { name: "创建项目", exact: true });
  await expect(form.getByLabel("本地保存位置")).toHaveValue(storage.default_root, { timeout: 30000 });
  await form.getByLabel("项目名", { exact: true }).fill("External Storage");
  await form.getByLabel("英文缩写").fill("ES");
  await form.getByLabel("本地保存位置").fill(selected);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `../.tmp-shots/storage-live-create-${width}.png`, fullPage: true });
  }
  const createdResponse = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/projects" && response.request().method() === "POST",
  );
  await form.getByRole("button", { name: "创建项目", exact: true }).click();
  const response = await createdResponse;
  expect(response.ok()).toBe(true);
  const project = await response.json();
  expect(project.storage_parent).toBe(selected);
  expect(project.directory).toBe(selected + separator + project.slug);
  expect(project.git_branch).toBe("project/" + project.slug);
  expect(project.remote_url).toBe("https://github.com/WaterProMax/HexaGraph.git");
  await expect(page).toHaveURL(new RegExp(`/projects/${project.id}$`));
  const repository = await (await request.get(`/api/projects/${project.id}/repository`)).json();
  expect(repository.directory).toBe(project.directory);
  expect(repository.commits.length).toBeGreaterThan(0);
  expect(repository.branches.some((branch: { name: string }) => branch.name === project.git_branch)).toBe(true);
  const local = await request.get(`/api/projects/${project.id}/local-run`);
  expect(local.ok()).toBe(true);
  expect((await local.json()).available).toBe(false);
  expect(errors).toEqual([]);
});
