/**
 * 保持 Render 免费实例不休眠：每 10 分钟访问一次 /healthz。
 * Render 免费 Web Service 闲置 15 分钟会自动休眠，冷启动约 50 秒。
 * 部署：wrangler deploy（见 README-deploy.md）
 */

export default {
  async scheduled(event, env, ctx) {
    const target = (env.TARGET || "").replace(/\/+$/, "");
    if (!target) return;
    ctx.waitUntil(
      fetch(target + "/healthz", {
        headers: { "User-Agent": "terracemax-keepalive/1.0" },
      }).then(async (r) => {
        console.log("keepalive", target, r.status);
      })
    );
  },

  async fetch() {
    return new Response("keepalive worker: ok\n", {
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  },
};
