/** Wait for the dedicated worker to control this page before Artalk.init().
 * An existing, different worker is never intentionally replaced. Sites with
 * their own worker must merge the image handler into that worker instead.
 */
export async function prepareBilibiliCDN({
  scriptURL = '/artalk-bilibili-sw.js',
  scope = '/',
  timeoutMs = 10000,
} = {}) {
  const fail = (message) => new Error(`[emoticons] ${message}`);
  if (!globalThis.isSecureContext || globalThis.location?.protocol !== 'https:' ||
      !globalThis.navigator?.serviceWorker) {
    throw fail('需要支持 Service Worker 的 HTTPS 页面；也可改用仓库 CDN 版表情。');
  }
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > 2147483647) {
    throw fail('timeoutMs 必须是正数，且不超过 2147483647。');
  }
  const page = new URL(location.href);
  const script = new URL(scriptURL, page);
  const targetScope = new URL(scope, page);
  if (script.origin !== page.origin || targetScope.origin !== page.origin ||
      script.username || script.password || script.hash || targetScope.search ||
      targetScope.hash || !targetScope.pathname.endsWith('/')) {
    throw fail('worker 必须使用博客同源 URL；scope 必须是不含查询和片段的同源目录。');
  }
  if (!page.href.startsWith(targetScope.href)) {
    throw fail('当前页面不在指定 scope 内；请调整 worker 部署目录和 scope。');
  }

  const sw = navigator.serviceWorker;
  const deadline = Date.now() + timeoutMs;
  const expired = () => fail('等待 Service Worker 控制当前页面超时；请检查脚本路径、scope、浏览器权限和控制台，成功前不要初始化原生 CDN 表情。');
  const checkWorker = (worker) => {
    if (worker && worker.scriptURL !== script.href) {
      throw fail(`已有其他 Service Worker（${worker.scriptURL}）；请将图片处理分支合并到现有 worker，不要替换它。`);
    }
  };
  // Bound registration discovery and installation as well as controller wait.
  const bounded = (action) => new Promise((resolve, reject) => {
    const remaining = deadline - Date.now();
    if (remaining <= 0) { reject(expired()); return; }
    const timer = setTimeout(() => reject(expired()), remaining);
    Promise.resolve().then(action).then(
      (value) => { clearTimeout(timer); resolve(value); },
      (error) => { clearTimeout(timer); reject(error); },
    );
  });

  checkWorker(sw.controller);
  for (const registration of await bounded(() => sw.getRegistrations())) {
    // Check overlapping scopes too: do not shadow a different site's worker.
    if (targetScope.href.startsWith(registration.scope) ||
        registration.scope.startsWith(targetScope.href) ||
        page.href.startsWith(registration.scope)) {
      for (const state of ['active', 'waiting', 'installing']) {
        checkWorker(registration[state]);
      }
    }
  }
  checkWorker(sw.controller);
  let registration;
  try {
    registration = await bounded(() => sw.register(script.href, { scope: targetScope.href }));
  } catch (error) {
    throw fail(`无法注册 worker；请检查博客同源脚本路径、JavaScript MIME 类型和 scope。${error.message}`);
  }

  await new Promise((resolve, reject) => {
    let timer;
    const finish = (error) => {
      clearTimeout(timer);
      sw.removeEventListener('controllerchange', check);
      if (error) reject(error); else resolve();
    };
    const check = () => {
      try {
        checkWorker(sw.controller);
        if (sw.controller) finish();
      } catch (error) { finish(error); }
    };
    // Subscribe before checking so even first-visit clients.claim() is caught.
    sw.addEventListener('controllerchange', check);
    timer = setTimeout(() => finish(expired()), Math.max(0, deadline - Date.now()));
    check();
  });
  return registration;
}
