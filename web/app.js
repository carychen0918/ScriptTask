const state = {
  me: null,
  pages: [],
  page: "dashboard",
  title: "总览",
  timer: null,
  editing: null,
  dashTab: "overview",
  logStatus: "",
  logTaskId: "",
  logTaskName: "",
  logFrom: "",
  logTo: "",
  logPage: 1,
  logPageSize: 20,
};

const TITLES = { dashboard: "总览", tasks: "任务", projects: "项目", envs: "环境", workflows: "流程编排", nodes: "节点", logs: "执行记录", files: "文件库", vars: "环境变量", notify: "通知告警", users: "用户权限", assistant: "智能助手", settings: "设置" };
const MIRRORS = [
  ["清华", "https://pypi.tuna.tsinghua.edu.cn/simple"],
  ["阿里云", "https://mirrors.aliyun.com/pypi/simple"],
  ["中科大", "https://pypi.mirrors.ustc.edu.cn/simple"],
  ["华为云", "https://mirrors.huaweicloud.com/repository/pypi/simple"],
  ["腾讯云", "https://mirrors.cloud.tencent.com/pypi/simple"],
  ["官方", "https://pypi.org/simple"],
];

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}
function pill(status) {
  const text = { success: "成功", failed: "失败", running: "运行中", queued: "排队", stopped: "已停止", online: "在线", offline: "离线", manual: "手动", interval: "间隔", once: "一次", cron: "Cron" }[status] || status || "未运行";
  return `<span class="pill ${esc(status)}">${esc(text)}</span>`;
}
function toast(message, ok = true) {
  const node = document.createElement("div");
  node.className = "toast" + (ok ? "" : " bad");
  node.textContent = message;
  document.getElementById("toasts").appendChild(node);
  setTimeout(() => node.remove(), 3200);
}
let modalDismiss = null;
function closeModal() {
  modalDismiss = null;
  const root = document.getElementById("modal");
  root.hidden = true;
  root.innerHTML = "";
}
function modal(html, wide = false, onDismiss = null) {
  modalDismiss = onDismiss;
  const root = document.getElementById("modal");
  root.hidden = false;
  root.innerHTML = `<div class="mask${wide ? " center" : ""}"><div class="dialog${wide ? " wide" : ""}">${html}</div></div>`;
  root.querySelector(".mask").addEventListener("click", (event) => {
    if (event.target !== event.currentTarget) return;
    if (modalDismiss) modalDismiss();
    else closeModal();
  });
}
function confirmBox(text) {
  return new Promise((resolve) => {
    modal(`<h3>请确认</h3><p>${esc(text)}</p><div class="actions"><button class="btn ghost" id="no">取消</button><button class="btn danger" id="yes">确定</button></div>`);
    document.querySelector("#modal .mask").classList.add("center");
    document.querySelector("#modal .dialog").classList.add("compact");
    document.getElementById("no").onclick = () => { closeModal(); resolve(false); };
    document.getElementById("yes").onclick = () => { closeModal(); resolve(true); };
  });
}
async function api(path, opt = {}) {
  const headers = {};
  let body;
  if (opt.body instanceof FormData) body = opt.body;
  else if (opt.body !== undefined) { headers["Content-Type"] = "application/json"; body = JSON.stringify(opt.body); }
  const res = await fetch(path, { method: opt.method || "GET", headers, body });
  if (opt.raw) return res;
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !path.startsWith("/api/login")) { showLogin(); throw new Error(data.error || "请先登录"); }
  if (!res.ok || data.ok === false) throw new Error(data.error || "请求失败");
  return data;
}
function val(id) { return document.getElementById(id)?.value ?? ""; }
function checked(id) { return !!document.getElementById(id)?.checked; }
function splitInterval(sec) {
  sec = Number(sec) || 0;
  if (sec && sec % 86400 === 0) return [sec / 86400, 86400];
  if (sec && sec % 3600 === 0) return [sec / 3600, 3600];
  if (sec && sec % 60 === 0) return [sec / 60, 60];
  return [sec || 5, 60];
}
function options(list, value, placeholder = "不指定") {
  const head = `<option value="">${esc(placeholder)}</option>`;
  return head + list.map((item) => `<option value="${item.id}" ${String(item.id) === String(value || "") ? "selected" : ""}>${esc(item.name)}</option>`).join("");
}

function showLogin() {
  clearInterval(state.timer);
  document.getElementById("app").innerHTML = `
    <div class="login">
      <section class="login-copy">
        <img class="mark" src="/icon.png" width="56" height="56" alt="ScriptTask">
        <h1>把 Python 脚本<br>放进一个桌面调度台</h1>
        <p>定时任务、虚拟环境、在线改代码、流程编排和告警都在本机完成。不需要授权码，也不需要 Docker。</p>
        <div class="points">
          <div><strong>Cron / 间隔 / 一次</strong><span>到点运行，失败可重试</span></div>
          <div><strong>项目与环境</strong><span>ZIP、Git、多版本 Python</span></div>
          <div><strong>流程即接口</strong><span>脚本可以直接被 HTTP 调用</span></div>
          <div><strong>告警</strong><span>邮件、钉钉、飞书、企业微信</span></div>
        </div>
      </section>
      <form class="login-card" id="login-form">
        <h2>登录 ScriptTask</h2>
        <p class="muted">默认账号 admin / admin123，可在用户页修改。</p>
        <label class="field"><span>账号</span><input id="username" value="admin" autocomplete="username"></label>
        <label class="field"><span>密码</span><input id="password" type="password" value="admin123" autocomplete="current-password"></label>
        <button class="btn primary" type="submit">进入调度台</button>
      </form>
    </div>`;
  document.getElementById("login-form").onsubmit = async (event) => {
    event.preventDefault();
    try {
      await api("/api/login", { method: "POST", body: { username: val("username"), password: val("password") } });
      await boot();
    } catch (error) { toast(error.message, false); }
  };
}

const NAV_GROUPS = [["工作", ["dashboard", "tasks", "workflows", "projects", "envs"]], ["运行", ["nodes", "logs"]], ["配置", ["files", "vars", "notify", "users", "assistant", "settings"]]];
const SUBS = { dashboard: "系统状态、任务执行和本机性能", tasks: "创建、调度和立即运行", workflows: "把多个脚本连成流程", projects: "管理脚本所在的目录", envs: "为每个环境单独安装插件", nodes: "把任务分到其他电脑", logs: "查看每一次执行", files: "脚本可以直接读取的文件", vars: "所有任务都能读到的变量", notify: "失败或成功时发出通知", users: "账号和页面权限", assistant: "用一句话管理任务", settings: "主题、日志和退出程序" };
const SCHEDULES = [["manual", "手动"], ["interval", "间隔"], ["once", "一次"], ["cron", "Cron"]];
function scheduleOptions(current) {
  return SCHEDULES.map(([value, label]) => `<option value="${value}" ${current === value ? "selected" : ""}>${label}</option>`).join("");
}
function shell() {
  const allowed = new Set(state.pages.filter((page) => state.me.permissions.includes(page.id)).map((page) => page.id));
  const labels = Object.fromEntries(state.pages.map((page) => [page.id, page.label]));
  const nav = NAV_GROUPS.map(([name, ids]) => {
    const buttons = ids.filter((id) => allowed.has(id)).map((id) => `<button data-page="${id}" class="${id === state.page ? "active" : ""}">${esc(labels[id] || TITLES[id])}</button>`).join("");
    return buttons ? `<div class="nav-label">${name}</div>${buttons}` : "";
  }).join("");
  document.getElementById("app").innerHTML = `
    <div class="shell">
      <aside class="side">
        <div class="brand"><img class="mark" src="/icon.png" width="42" height="42" alt="ScriptTask"><div><b>ScriptTask</b><small>轻量调度台</small></div></div>
        <nav class="nav">${nav}</nav>
        <div class="side-foot"><span class="avatar">${esc((state.me.username || "U").slice(0, 1).toUpperCase())}</span><span>${esc(state.me.username)}</span></div>
      </aside>
      <section class="main">
        <header class="top"><div><h2 id="title">${esc(state.title)}</h2><p class="page-sub" id="subtitle">${esc(SUBS[state.page] || "")}</p></div><div class="row"><button class="btn small ghost" id="theme">主题</button><button class="btn small" id="logout">退出登录</button></div></header>
        <div class="content" id="content"></div>
      </section>
    </div>`;
  document.querySelectorAll("[data-page]").forEach((button) => button.onclick = () => go(button.dataset.page));
  document.getElementById("logout").onclick = async () => { await api("/api/logout", { method: "POST", body: {} }); showLogin(); };
  document.getElementById("theme").onclick = () => {
    const dark = !document.documentElement.classList.contains("dark");
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("st-theme", dark ? "dark" : "light");
    api("/api/settings", { method: "PUT", body: { theme: dark ? "dark" : "light" } }).catch(() => {});
  };
}

function pageFromHash() {
  const page = decodeURIComponent((location.hash || "").replace(/^#/, "").split("/")[0] || "");
  return TITLES[page] ? page : "";
}
async function go(page) {
  if (!TITLES[page]) page = "dashboard";
  state.page = page;
  state.title = TITLES[page];
  if (location.hash !== "#" + page) location.hash = page;
  clearInterval(state.timer);
  if (!document.getElementById("content")) shell();
  document.querySelectorAll("[data-page]").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
  const title = document.getElementById("title");
  if (title) title.textContent = state.title;
  const subtitle = document.getElementById("subtitle");
  if (subtitle) subtitle.textContent = SUBS[page] || "";
  const content = document.getElementById("content");
  content.innerHTML = `<p class="muted">正在加载…</p>`;
  try { await PAGES[page](); }
  catch (error) { content.innerHTML = `<div class="card">${esc(error.message)}</div>`; }
}

const PAGES = {
  async dashboard() {
    const data = await api("/api/dashboard");
    const tabs = [["overview", "系统概览"], ["tasks", "任务监控"], ["nodes", "工作节点"], ["perf", "性能"], ["charts", "详细图表"]];
    document.getElementById("content").innerHTML = `
      <div class="row" style="justify-content:space-between;margin-bottom:12px">
        <div class="dash-tabs">${tabs.map(([id, label]) => `<button type="button" data-dash="${id}" class="${state.dashTab === id ? "on" : ""}">${label}</button>`).join("")}</div>
        <button class="btn" id="dash-refresh">刷新数据</button>
      </div>
      <div id="dash-panel">${dashPanel(data)}</div>`;
    document.querySelectorAll("[data-dash]").forEach((button) => button.onclick = () => { state.dashTab = button.dataset.dash; PAGES.dashboard(); });
    document.getElementById("dash-refresh").onclick = () => PAGES.dashboard();
    bindDashboard();
    clearInterval(state.timer);
    state.timer = setInterval(() => {
      if (state.page !== "dashboard") return;
      if (document.activeElement && document.activeElement.id === "task-find") return;
      PAGES.dashboard().catch(() => {});
    }, 5000);
  },
  async tasks() {
    const [tasks, projects, envs, nodes] = await Promise.all([api("/api/tasks"), api("/api/projects"), api("/api/envs"), api("/api/nodes")]);
    state.cache = { tasks: tasks.items, projects: projects.items, envs: envs.items, nodes: nodes.items.filter((item) => !item.local) };
    document.getElementById("content").innerHTML = `
      <div class="row" style="justify-content:space-between;margin-bottom:12px">
        <div class="row">
          <input id="q" placeholder="搜索任务名或命令" style="min-width:220px">
          <input id="before" type="datetime-local" title="只看这个时间之前会跑的任务">
          <button class="btn" id="filter">筛选</button>
        </div>
        <button class="btn primary" id="create">新建任务</button>
      </div>
      <div id="task-box">${taskTable(tasks.items)}</div>`;
    document.getElementById("filter").onclick = async () => {
      const data = await api(`/api/tasks?q=${encodeURIComponent(val("q"))}&before=${encodeURIComponent(val("before"))}`);
      document.getElementById("task-box").innerHTML = taskTable(data.items);
      bindTasks();
    };
    document.getElementById("create").onclick = () => taskDialog();
    bindTasks();
  },
  async projects() {
    if (state.editing?.type === "files") return projectFiles(state.editing.id);
    const data = await api("/api/projects");
    const envs = await api("/api/envs");
    state.cache = { projects: data.items, envs: envs.items };
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><button class="btn primary" id="create">新建项目</button><button class="btn" id="upload">上传 ZIP</button></div>
      <div class="card">${table(["项目", "来源", "工作路径", "最近同步", "操作"], data.items.map((item) => [
        `<b>${esc(item.name)}</b><div class="muted">${esc(item.description || "")}</div>`,
        esc(item.source_type), esc(item.workdir || "/"), esc(item.last_sync_at || "—"),
        `<button class="btn small" data-files="${item.id}">代码</button> <button class="btn small" data-edit-project="${item.id}">编辑</button> <button class="btn small" data-sync="${item.id}">同步</button> <button class="btn small" data-project-pip="${item.id}">安装插件</button> <button class="btn small danger" data-del-project="${item.id}">删除</button>`
      ]))}</div>`;
    document.getElementById("create").onclick = () => projectDialog();
    document.getElementById("upload").onclick = () => uploadDialog();
    bindProjects();
  },
  async envs() {
    const [data, py] = await Promise.all([api("/api/envs"), api("/api/pythons")]);
    state.cache = { envs: data.items, pythons: py.items };
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><button class="btn primary" id="create">新建环境</button><button class="btn" id="rescan">重新扫描 Python</button></div>
      <div class="card">${table(["环境", "解释器", "虚拟环境", "操作"], data.items.map((item) => [
        `<b>${esc(item.name)}</b><div class="muted">${esc(item.description || "")}</div>`,
        esc(item.python_path), esc(item.venv_path || "使用解释器本身"),
        `<button class="btn small" data-pip="${item.id}">安装插件</button> <button class="btn small" data-pkgs="${item.id}">已装插件</button> <button class="btn small" data-shell="${item.id}">执行命令</button> <button class="btn small danger" data-del-env="${item.id}">删除</button>`
      ]))}</div>`;
    document.getElementById("create").onclick = () => envDialog();
    document.getElementById("rescan").onclick = async () => { state.cache.pythons = (await api("/api/pythons")).items; toast(`找到 ${state.cache.pythons.length} 个解释器`); };
    bindEnvs();
  },
  async workflows() {
    if (state.editing?.type === "workflow") return workflowEditor(state.editing.id);
    const data = await api("/api/workflows");
    state.cache = { workflows: data.items };
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><button class="btn primary" id="create">新建流程</button></div>
      <div class="card">${table(["流程", "调度", "外部触发", "操作"], data.items.map((item) => [
        `<b>${esc(item.name)}</b><div class="muted">${esc(item.description || "")} · ${item.graph.nodes.length} 个节点</div>`,
        pill(item.schedule_type) + " " + (item.enabled ? "启用" : "未启用"),
        `<code>${esc(location.origin + "/api/hooks/" + item.hook_token)}</code>`,
        `<button class="btn small" data-wf="${item.id}">编排</button> <button class="btn small" data-run-wf="${item.id}">运行</button> <button class="btn small danger" data-del-wf="${item.id}">删除</button>`
      ]))}</div>`;
    document.getElementById("create").onclick = async () => {
      const created = await api("/api/workflows", { method: "POST", body: { name: "未命名流程", graph: { nodes: [], edges: [] }, schedule_type: "manual" } });
      state.editing = { type: "workflow", id: created.id };
      go("workflows");
    };
    document.querySelectorAll("[data-wf]").forEach((button) => button.onclick = () => { state.editing = { type: "workflow", id: Number(button.dataset.wf) }; go("workflows"); });
    document.querySelectorAll("[data-run-wf]").forEach((button) => button.onclick = () => runWorkflow(Number(button.dataset.runWf)));
    document.querySelectorAll("[data-del-wf]").forEach((button) => button.onclick = async () => {
      if (await confirmBox("删除这个流程？")) { await api(`/api/workflows/${button.dataset.delWf}`, { method: "DELETE" }); go("workflows"); }
    });
  },
  async nodes() {
    const data = await api("/api/nodes");
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><button class="btn primary" id="create">添加工作节点</button></div>
      <div class="card">${table(["节点", "状态", "CPU", "内存", "磁盘", "操作"], data.items.map((item) => [
        `<b>${esc(item.name)}</b><div class="muted">${esc(item.platform || "")} ${esc(item.host || "")}</div>`,
        pill(item.status), `${item.cpu || 0}%`, `${item.mem || 0}%`, `${item.disk || 0}%`,
        item.local ? "主控同时负责任务执行" : `<button class="btn small danger" data-del-node="${item.id}">删除</button>`
      ]))}</div>
      <p class="muted">远程电脑不需要 Docker。添加节点后，把启动命令复制到那台电脑执行即可。远程任务使用那台电脑启动代理时的 Python。</p>`;
    document.getElementById("create").onclick = async () => {
      const name = prompt("节点名称", "办公室电脑");
      if (!name) return;
      const created = await api("/api/nodes", { method: "POST", body: { name } });
      modal(`<h3>节点已创建</h3><p>在工作电脑上进入本程序目录后执行：</p><pre class="log">py -3 run.py --agent --master ${esc(location.origin)} --token ${esc(created.token)} --name ${esc(name)}</pre><div class="actions"><button class="btn primary" id="ok">知道了</button></div>`);
      document.getElementById("ok").onclick = () => { closeModal(); go("nodes"); };
    };
    document.querySelectorAll("[data-del-node]").forEach((button) => button.onclick = async () => {
      if (await confirmBox("删除这个节点？")) { await api(`/api/nodes/${button.dataset.delNode}`, { method: "DELETE" }); go("nodes"); }
    });
    clearInterval(state.timer);
    state.timer = setInterval(() => { if (state.page === "nodes" && !state.editing) PAGES.nodes().catch(() => {}); }, 5000);
  },
  async logs() {
    const status = state.logStatus || "";
    const taskId = state.logTaskId || "";
    const timeFrom = state.logFrom || "";
    const timeTo = state.logTo || "";
    const page = Math.max(1, Number(state.logPage) || 1);
    const pageSize = Number(state.logPageSize) || 20;
    const params = new URLSearchParams();
    params.set("page", String(page));
    params.set("page_size", String(pageSize));
    if (status) params.set("status", status);
    if (taskId) params.set("task_id", taskId);
    if (timeFrom) params.set("from", timeFrom);
    if (timeTo) params.set("to", timeTo);
    const data = await api("/api/runs?" + params.toString());
    state.logPage = data.page || page;
    state.logPageSize = data.page_size || pageSize;
    const total = Number(data.total) || 0;
    const totalPages = Math.max(1, Math.ceil(total / (data.page_size || pageSize)));
    const statuses = [["", "全部状态"], ["success", "成功"], ["failed", "失败"], ["running", "运行中"], ["queued", "排队"], ["stopped", "已停止"]];
    const taskOptions = (data.tasks || []).map((item) => `<option value="${item.id}" ${String(item.id) === String(taskId) ? "selected" : ""}>${esc(item.name)}</option>`).join("");
    const sizeOptions = [10, 20, 50, 100].map((size) => `<option value="${size}" ${Number(data.page_size) === size ? "selected" : ""}>${size} 条/页</option>`).join("");
    document.getElementById("content").innerHTML = `
      <div class="card filters">
        <div class="row">
          <label class="filter-field"><span>任务</span>
            <select id="task_id"><option value="">全部任务</option>${taskOptions}</select>
          </label>
          <label class="filter-field"><span>状态</span>
            <select id="status">${statuses.map(([value, label]) => `<option value="${value}" ${value === status ? "selected" : ""}>${label}</option>`).join("")}</select>
          </label>
          <label class="filter-field"><span>开始时间</span><input type="datetime-local" id="time_from" value="${esc(timeFrom)}"></label>
          <label class="filter-field"><span>结束时间</span><input type="datetime-local" id="time_to" value="${esc(timeTo)}"></label>
          <div class="row filter-actions">
            <button class="btn primary" id="filter">筛选</button>
            <button class="btn ghost" id="reset-filter">重置</button>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="row pager-bar">
          <div class="muted">共 ${total} 条，第 ${state.logPage}/${totalPages} 页</div>
          <div class="row">
            <select id="page_size">${sizeOptions}</select>
            <button class="btn small" id="prev-page" ${state.logPage <= 1 ? "disabled" : ""}>上一页</button>
            <button class="btn small" id="next-page" ${state.logPage >= totalPages ? "disabled" : ""}>下一页</button>
          </div>
        </div>
        ${table(["记录", "对象", "触发", "状态", "开始时间", "时长", "操作"], data.items.map((row) => [
          row.id, esc(row.task_name || row.workflow_name || ""), esc(row.trigger || ""), pill(row.status), esc(row.started_at || row.created_at || "—"),
          esc(runDuration(row) || "—"),
          `<button class="btn small" data-log="${row.id}">日志</button> ${row.status === "running" || row.status === "queued" ? `<button class="btn small danger" data-stop="${row.id}">停止</button>` : ""} <a class="btn small" href="/api/runs/${row.id}/log?download=1">下载</a>`
        ]))}
      </div>`;
    const applyFilter = (resetPage = true) => {
      state.logTaskId = val("task_id");
      const selected = (data.tasks || []).find((item) => String(item.id) === String(state.logTaskId));
      state.logTaskName = selected ? selected.name : "";
      state.logStatus = val("status");
      state.logFrom = val("time_from");
      state.logTo = val("time_to");
      state.logPageSize = Number(val("page_size") || 20);
      if (resetPage) state.logPage = 1;
      go("logs");
    };
    document.getElementById("filter").onclick = () => applyFilter(true);
    document.getElementById("reset-filter").onclick = () => {
      state.logTaskId = "";
      state.logTaskName = "";
      state.logStatus = "";
      state.logFrom = "";
      state.logTo = "";
      state.logPage = 1;
      state.logPageSize = 20;
      go("logs");
    };
    document.getElementById("page_size").onchange = () => applyFilter(true);
    document.getElementById("prev-page").onclick = () => {
      if (state.logPage <= 1) return;
      state.logPage -= 1;
      go("logs");
    };
    document.getElementById("next-page").onclick = () => {
      if (state.logPage >= totalPages) return;
      state.logPage += 1;
      go("logs");
    };
    document.querySelectorAll("[data-log]").forEach((button) => button.onclick = () => showLog(button.dataset.log));
    document.querySelectorAll("[data-stop]").forEach((button) => button.onclick = async () => { await api(`/api/runs/${button.dataset.stop}/stop`, { method: "POST", body: {} }); go("logs"); });
  },
  async files() {
    const data = await api("/api/vault");
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><input type="file" id="file"><input id="note" placeholder="备注"><button class="btn primary" id="upload">上传到文件库</button></div>
      <div class="card">${table(["文件", "路径", "大小", "操作"], data.items.map((item) => [
        esc(item.name), `<code>${esc(item.path)}</code>`, item.size, `<a class="btn small" href="/api/vault/${item.id}/download">下载</a> <button class="btn small danger" data-del-file="${item.id}">删除</button>`
      ]))}</div>
      <p class="muted">脚本里可以直接读取上面的绝对路径。这些文件不会随项目删除。</p>`;
    document.getElementById("upload").onclick = async () => {
      const file = document.getElementById("file").files[0];
      if (!file) return toast("请选择文件", false);
      const body = new FormData();
      body.append("file", file);
      body.append("note", val("note"));
      await api("/api/vault", { method: "POST", body });
      toast("已保存");
      go("files");
    };
    document.querySelectorAll("[data-del-file]").forEach((button) => button.onclick = async () => {
      if (await confirmBox("删除这个文件？")) { await api(`/api/vault/${button.dataset.delFile}`, { method: "DELETE" }); go("files"); }
    });
  },
  async vars() {
    const data = await api("/api/vars");
    document.getElementById("content").innerHTML = `
      <div class="card" style="margin-bottom:12px">
        <div class="row"><input id="key" placeholder="变量名，如 DB_HOST"><input id="value" placeholder="值"><label class="row"><input type="checkbox" id="secret"> 敏感</label><button class="btn primary" id="save">保存</button></div>
        <p class="muted">脚本里用 os.getenv("变量名") 读取。敏感变量在列表里不回显。</p>
      </div>
      <div class="card">${table(["变量", "值", "操作"], data.items.map((item) => [esc(item.key), item.secret ? "••••••" : esc(item.value), `<button class="btn small danger" data-del-var="${item.id}">删除</button>`]))}</div>`;
    document.getElementById("save").onclick = async () => {
      await api("/api/vars", { method: "POST", body: { key: val("key"), value: val("value"), secret: checked("secret") } });
      toast("已保存"); go("vars");
    };
    document.querySelectorAll("[data-del-var]").forEach((button) => button.onclick = async () => { await api(`/api/vars/${button.dataset.delVar}`, { method: "DELETE" }); go("vars"); });
  },
  async notify() {
    const data = await api("/api/notify");
    const n = data.notify;
    document.getElementById("content").innerHTML = `
      <div class="card">
        <label class="row"><input type="checkbox" id="on_failure" ${n.on_failure ? "checked" : ""}> 失败时通知</label>
        <label class="row"><input type="checkbox" id="on_success" ${n.on_success ? "checked" : ""}> 成功时也通知</label>
        <h3>邮件</h3>
        <div class="row"><input id="host" placeholder="SMTP 主机" value="${esc(n.email.host)}"><input id="port" style="width:90px" value="${esc(n.email.port || 465)}"><input id="mail_user" placeholder="用户名" value="${esc(n.email.user)}"><input id="mail_pass" type="password" placeholder="${n.email.has_password ? "已保存，留空不修改" : "密码或授权码"}"></div>
        <div class="row"><input id="mail_from" placeholder="发件人" value="${esc(n.email.mail_from)}"><input id="mail_to" placeholder="收件人" value="${esc(n.email.mail_to)}"><label><input type="checkbox" id="ssl" ${n.email.ssl !== false ? "checked" : ""}> SSL</label></div>
        <h3>机器人 Webhook</h3>
        <label class="field"><span>钉钉</span><input id="ding" value="${esc(n.dingtalk.webhook || "")}"></label>
        <label class="field"><span>钉钉加签，留空不修改</span><input id="ding_secret" type="password" placeholder="${n.dingtalk.has_secret ? "已保存" : "可选"}"></label>
        <label class="field"><span>飞书</span><input id="feishu" value="${esc(n.feishu.webhook || "")}"></label>
        <label class="field"><span>企业微信</span><input id="wecom" value="${esc(n.wecom.webhook || "")}"></label>
        <div class="actions"><button class="btn" data-test="dingtalk">测试钉钉</button><button class="btn" data-test="feishu">测试飞书</button><button class="btn" data-test="wecom">测试企微</button><button class="btn" data-test="email">测试邮件</button><button class="btn primary" id="save">保存</button></div>
      </div>`;
    document.getElementById("save").onclick = async () => {
      await api("/api/notify", { method: "PUT", body: { on_failure: checked("on_failure"), on_success: checked("on_success"), email: { host: val("host"), port: Number(val("port") || 465), ssl: checked("ssl"), user: val("mail_user"), password: val("mail_pass"), mail_from: val("mail_from"), mail_to: val("mail_to") }, dingtalk: { webhook: val("ding"), secret: val("ding_secret") }, feishu: { webhook: val("feishu") }, wecom: { webhook: val("wecom") } } });
      toast("通知已保存");
    };
    document.querySelectorAll("[data-test]").forEach((button) => button.onclick = async () => {
      try { await api("/api/notify/test", { method: "POST", body: { channel: button.dataset.test } }); toast("已发送"); }
      catch (error) { toast(error.message, false); }
    });
  },
  async users() {
    const data = await api("/api/users");
    state.cache = data;
    document.getElementById("content").innerHTML = `
      <div class="row" style="margin-bottom:10px"><button class="btn primary" id="create">新建用户</button></div>
      <div class="card">${table(["用户", "角色", "权限", "操作"], data.items.map((item) => [
        esc(item.username), item.role === "admin" ? "管理员" : "普通用户", esc(item.permissions.join("、")),
        `<button class="btn small" data-edit-user="${item.id}">编辑</button> <button class="btn small danger" data-del-user="${item.id}">删除</button>`
      ]))}</div>
      <p class="muted">普通用户只能看到自己的项目，以及被加为协同人员的项目。</p>`;
    document.getElementById("create").onclick = () => userDialog();
    document.querySelectorAll("[data-edit-user]").forEach((button) => button.onclick = () => userDialog(data.items.find((item) => item.id === Number(button.dataset.editUser))));
    document.querySelectorAll("[data-del-user]").forEach((button) => button.onclick = async () => {
      if (await confirmBox("删除这个用户？")) { await api(`/api/users/${button.dataset.delUser}`, { method: "DELETE" }); go("users"); }
    });
  },
  async assistant() {
    document.getElementById("content").innerHTML = `
      <div class="card chat" id="chat"><div class="bubble bot">可以说：系统状态、列出任务、运行任务 示例：打印时间、创建任务 每日问候 每 5 分钟 命令 python main.py 项目 hello</div></div>
      <div class="row" style="margin-top:10px"><input id="message" style="flex:1" placeholder="用一句话管理任务"><button class="btn primary" id="send">发送</button></div>`;
    const send = async () => {
      const message = val("message").trim();
      if (!message) return;
      const chat = document.getElementById("chat");
      chat.insertAdjacentHTML("beforeend", `<div class="bubble user">${esc(message)}</div>`);
      document.getElementById("message").value = "";
      try {
        const data = await api("/api/assistant", { method: "POST", body: { message } });
        chat.insertAdjacentHTML("beforeend", `<div class="bubble bot">${esc(data.reply)}</div>`);
      } catch (error) { chat.insertAdjacentHTML("beforeend", `<div class="bubble bot">${esc(error.message)}</div>`); }
    };
    document.getElementById("send").onclick = send;
    document.getElementById("message").onkeydown = (event) => { if (event.key === "Enter") send(); };
  },
  async settings() {
    const data = await api("/api/settings");
    document.getElementById("content").innerHTML = `
      <div class="card">
        <p>版本 ${esc(data.version)}。这是本地桌面版，<b>没有授权码，也不限制任务、项目和环境数量</b>。</p>
        <p class="muted">数据目录：${esc(data.data_dir)}</p>
        <label class="field"><span>界面</span><select id="theme"><option value="light" ${data.theme !== "dark" ? "selected" : ""}>明亮</option><option value="dark" ${data.theme === "dark" ? "selected" : ""}>暗色</option></select></label>
        <label class="field"><span>日志保留天数</span><input id="days" type="number" value="${esc(data.log_keep_days)}"></label>
        <h3>可选模型</h3>
        <label class="row"><input type="checkbox" id="llm_on" ${data.llm.enabled ? "checked" : ""}> 启用兼容 OpenAI 的接口，只在本地助手听不懂时调用</label>
        <div class="row"><input id="base" placeholder="https://api.openai.com/v1" value="${esc(data.llm.base_url)}"><input id="model" placeholder="模型名" value="${esc(data.llm.model)}"></div>
        <label class="field"><span>API Key，留空不修改</span><input id="key" type="password" placeholder="${data.llm.has_key ? "已保存" : ""}"></label>
        <p class="muted">入站机器人令牌：${esc(data.bot_token)} 。把外部消息 POST 到 ${esc(location.origin)}/api/bots/inbound?token=令牌</p>
        <div class="actions">
          <button class="btn" id="rotate">重置令牌</button>
          <button class="btn" id="clean">清理过期日志</button>
          <button class="btn primary" id="save">保存</button>
          <button class="btn danger" id="quit">退出程序</button>
        </div>
      </div>`;
    document.getElementById("save").onclick = async () => {
      await api("/api/settings", { method: "PUT", body: { theme: val("theme"), log_keep_days: Number(val("days")), llm: { enabled: checked("llm_on"), base_url: val("base"), model: val("model"), api_key: val("key") } } });
      document.documentElement.classList.toggle("dark", val("theme") === "dark");
      toast("已保存");
    };
    document.getElementById("rotate").onclick = async () => { await api("/api/settings", { method: "PUT", body: { rotate_bot: true } }); go("settings"); };
    document.getElementById("clean").onclick = async () => { await api("/api/maintenance/cleanup", { method: "POST", body: { days: Number(val("days") || 30) } }); toast("已清理"); };
    document.getElementById("quit").onclick = async () => { if (await confirmBox("退出后调度会停止，直到下次打开。")) { await api("/api/shutdown", { method: "POST", body: {} }); toast("正在退出"); } };
  },
};

function parseStamp(value) {
  const text = String(value || "").trim();
  if (!text) return NaN;
  // Support both "YYYY-MM-DD HH:MM:SS" and "...SS.mmm".
  return Date.parse(text.replace(" ", "T"));
}
function formatDuration(ms) {
  let left = Math.max(0, Math.round(Number(ms) || 0));
  const hours = Math.floor(left / 3600000);
  left %= 3600000;
  const minutes = Math.floor(left / 60000);
  left %= 60000;
  const seconds = Math.floor(left / 1000);
  const millis = left % 1000;
  const parts = [];
  if (hours) parts.push(`${hours}小时`);
  if (minutes) parts.push(`${minutes}分`);
  if (seconds) parts.push(`${seconds}秒`);
  if (millis || !parts.length) parts.push(`${millis}毫秒`);
  return parts.join("");
}
function spent(start, end) {
  const a = parseStamp(start);
  const b = typeof end === "number" ? end : parseStamp(end);
  if (!a || !b || b < a) return "";
  return formatDuration(b - a);
}
function runDuration(row) {
  if (!row) return "";
  const start = row.started_at || row.created_at;
  if (!start) return "";
  if (row.finished_at) return spent(start, row.finished_at);
  if (row.status === "running") return spent(start, Date.now());
  return "";
}
function uptimeText(sec) {
  const value = Number(sec) || 0;
  if (value >= 3600) return `${(value / 3600).toFixed(1)} 小时`;
  return `${Math.max(1, Math.round(value / 60))} 分钟`;
}
function kpi(tone, value, label) {
  return `<div class="kpi"><i class="dot ${tone}"></i><b class="tone-${tone}">${value}</b><span>${label}</span></div>`;
}
function axisMax(value) {
  const number = Math.max(1, Math.ceil(Number(value) || 0));
  if (number <= 4) return number;
  return Math.ceil(number / 4) * 4;
}
function axisLabels(max) {
  if (max <= 1) return [1, 0];
  return [max, Math.round(max / 2), 0];
}
function hourPlot(values) {
  const max = axisMax(Math.max(0, ...values));
  const labels = axisLabels(max);
  const points = values.map((value, index) => {
    const x = (index / Math.max(1, values.length - 1)) * 100;
    const y = 100 - (value / max) * 100;
    return `${x.toFixed(2)},${y.toFixed(2)}`;
  });
  const grid = labels.map((value) => `<line x1="0" y1="${(100 - (value / max) * 100).toFixed(2)}" x2="100" y2="${(100 - (value / max) * 100).toFixed(2)}"></line>`).join("");
  const hits = values.map((value, hour) => `<span data-tip="${String(hour).padStart(2, "0")}:00&#10;计划 ${value} 次"></span>`).join("");
  return `<div class="plot"><div class="plot-y">${labels.map((value) => `<span>${value}</span>`).join("")}</div>
    <div class="plot-main"><svg class="area" viewBox="0 0 100 100" preserveAspectRatio="none">${grid}<polygon points="0,100 ${points.join(" ")} 100,100"></polygon><polyline points="${points.join(" ")}"></polyline></svg><div class="plot-hits">${hits}</div></div></div>
    <div class="axis">${[0, 3, 6, 9, 12, 15, 18, 21, 23].map((hour) => `<span>${String(hour).padStart(2, "0")}:00</span>`).join("")}</div>`;
}
function weekPlot(week) {
  const max = axisMax(Math.max(0, ...week.map((item) => item.success + item.failed)));
  const labels = axisLabels(max);
  const cols = week.map((item) => {
    const total = item.success + item.failed;
    const height = (total / max) * 100;
    const bad = total ? (item.failed / total) * 100 : 0;
    const ok = total ? (item.success / total) * 100 : 0;
    return `<div class="wcol" data-tip="${esc(item.day)}&#10;成功 ${item.success} 次&#10;失败 ${item.failed} 次"><div class="wbar${total ? "" : " zero"}" style="height:${total ? `${height}%` : "3px"}"><i class="bad" style="height:${bad}%"></i><i class="ok" style="height:${ok}%"></i></div></div>`;
  }).join("");
  const names = week.map((item) => `<span>${esc(item.day)}</span>`).join("");
  return `<div class="plot"><div class="plot-y">${labels.map((value) => `<span>${value}</span>`).join("")}</div><div class="week-cols">${cols}</div></div>
    <div class="week-names">${names}</div>
    <div class="legend"><i class="ok"></i>成功<i class="bad"></i>失败</div>`;
}
function distList(items, tone) {
  if (!items.length) return `<p class="muted">还没有数据。</p>`;
  return items.map((item) => `<div class="dist"><i class="dot ${tone}"></i><div><b>${esc(item.name)}</b><div class="muted">${item.count} 个任务</div></div><b>${item.count}</b></div>`).join("");
}
function dashOverview(data) {
  const host = data.host || {};
  const todayRate = data.today.total ? Math.round(data.today.success * 100 / data.today.total) : 0;
  const nodes = data.nodes || [];
  const online = nodes.filter((item) => item.status === "online").length;
  return `<section class="board">
      <b>系统概览</b><div class="muted">${esc(host.name || "本机")}</div>
      <div class="quad" style="margin-top:14px">${kpi("blue", data.counts.tasks, "任务数")}${kpi("green", data.counts.enabled, "活跃任务")}${kpi("purple", data.counts.envs, "环境数量")}${kpi("orange", data.counts.projects, "项目数量")}</div>
      <div class="split-2" style="margin-top:12px"><div class="strip"><b>工作节点</b><span>${online} / ${nodes.length} 已连接</span></div><div class="strip"><b>系统运行时间</b><span>${uptimeText(host.uptime)}</span></div></div>
      <p class="board-label">今日</p>
      <div class="trio">${kpi("blue", data.today.total, "执行次数")}${kpi("green", data.today.success, "成功次数")}${kpi("orange", `${todayRate}%`, "成功率")}</div>
      <p class="muted" style="margin-top:14px">${esc(host.system || "")} · ${esc(host.machine || "")}<br>Python ${esc(host.python || "")}</p>
    </section>`;
}
function dashTasks(data) {
  const paused = Math.max(0, data.counts.tasks - data.counts.enabled);
  const recent = (data.recent || []).map((row) => {
    const name = row.task_id ? `<button class="linkish" data-open-task="${row.task_id}" data-task-label="${esc(row.task_name || "")}">${esc(row.task_name || "任务")}</button>` : esc(row.workflow_name || "流程");
    const cost = runDuration(row);
    return `<div class="dist"><div>${name}<div class="muted">${esc(row.started_at || row.created_at || "")}${cost ? ` · ${esc(cost)}` : ""}</div></div><div class="row">${pill(row.status)}${row.id ? `<button class="linkish" data-log="${row.id}">日志</button>` : ""}</div></div>`;
  }).join("") || `<p class="muted">还没有执行记录。</p>`;
  const upcoming = (data.upcoming || []).length ? data.upcoming.map((row) => `<div class="dist"><button class="linkish" data-open-task="${row.id}" data-task-label="${esc(row.name)}">${esc(row.name)}</button><span class="muted">${esc(row.next_run_at)}</span></div>`).join("") : `<p class="muted">没有排期。手动任务不会自动跑。</p>`;
  return `<section class="board"><b>任务状态分布</b><div class="muted">当前任务状态</div><div class="split-2" style="margin-top:12px">${kpi("green", data.counts.enabled, "运行中")}${kpi("orange", paused, "已暂停")}</div></section>
    <div class="trio" style="margin-top:12px">
      <section class="board"><b>最近执行</b><div class="muted">最新的任务执行记录</div><div class="stack">${recent}</div></section>
      <section class="board"><b>项目任务分布</b><div class="muted">按项目统计</div><div class="stack">${distList((data.groups || {}).projects || [], "green")}</div></section>
      <section class="board"><b>环境任务分布</b><div class="muted">按环境统计</div><div class="stack">${distList((data.groups || {}).envs || [], "purple")}</div></section>
    </div>
    <section class="board" style="margin-top:12px"><b>即将执行</b><div class="stack">${upcoming}</div></section>
    <section class="board" style="margin-top:12px"><div class="row" style="justify-content:space-between;margin-bottom:8px"><b>每个任务的执行统计</b><input id="task-find" placeholder="输入任务名快速定位" value="${esc(state.taskStatQuery || "")}" style="min-width:220px"></div>${taskStatTable(data.task_stats || [])}</section>`;
}
function dashNodes(data) {
  const items = data.nodes || [];
  if (!items.length) return `<section class="board empty">未发现工作节点</section>`;
  return `<div class="quad">${items.map((item) => `<section class="board"><div class="row" style="justify-content:space-between"><b>${esc(item.name)}</b>${pill(item.status)}</div><div class="muted">${esc(item.host || "")}</div>${meter("CPU", item.cpu || 0)}${meter("内存", item.mem || 0)}${meter("磁盘", item.disk || 0)}</section>`).join("")}</div>`;
}
function dashPerf(data) {
  const sys = data.system || {};
  const peak = (data.series || []).reduce((max, item) => Math.max(max, Number(item.cpu) || 0), Number(sys.cpu) || 0);
  const used = Math.max(0, (Number(sys.mem_total_gb) || 0) - (Number(sys.mem_avail_gb) || 0));
  const diskUsed = Math.max(0, (Number(sys.disk_total_gb) || 0) - (Number(sys.disk_free_gb) || 0));
  return `<section class="board"><b>CPU 性能</b><div class="muted">${sys.cores || 1} 核</div><div class="split-2" style="margin-top:12px">${kpi("green", `${sys.cpu}%`, "当前占用")}${kpi("orange", `${peak}%`, "采样峰值")}</div></section>
    <section class="board" style="margin-top:12px"><b>内存性能</b><div class="muted">总计 ${sys.mem_total_gb || 0} GB</div><div class="trio" style="margin-top:12px">${kpi("blue", `${sys.mem}%`, "已用")}${kpi("green", `${sys.mem_avail_gb || 0} GB`, "可用")}${kpi("purple", `${used.toFixed(2)} GB`, "已占用")}</div>${meter("物理内存", sys.mem)}<p class="muted">${used.toFixed(2)} GB / ${sys.mem_total_gb || 0} GB</p></section>
    <section class="board" style="margin-top:12px"><b>磁盘使用情况</b><div class="quad" style="margin-top:12px">${kpi("blue", `${diskUsed.toFixed(1)} GB`, "已用")}${kpi("green", `${sys.disk_free_gb || 0} GB`, "剩余")}${kpi("purple", `${sys.disk_total_gb || 0} GB`, "总计")}${kpi("orange", `${sys.disk}%`, "占用")}</div>${meter("磁盘", sys.disk)}</section>`;
}
function dashCharts(data) {
  const hours = (data.hours || []).length === 24 ? data.hours : Array(24).fill(0);
  const total = hours.reduce((sum, item) => sum + item, 0);
  let peakHour = 0;
  hours.forEach((value, index) => { if (value > hours[peakHour]) peakHour = index; });
  const peak = hours[peakHour] || 0;
  const morning = hours.slice(6, 12).reduce((sum, item) => sum + item, 0);
  const afternoon = hours.slice(12, 18).reduce((sum, item) => sum + item, 0);
  const evening = hours.slice(18, 24).reduce((sum, item) => sum + item, 0);
  const span = morning + afternoon + evening || 1;
  const share = (value) => `${value} 次，占 ${Math.round(value * 100 / span)}%`;
  const empty = total ? `全天计划 ${total} 次，最多在 ${String(peakHour).padStart(2, "0")}:00，这一小时 ${peak} 次。` : "今天没有启用的定时任务，所以每个小时都是 0 次。";
  return `<section class="board"><b>任务小时分布</b><div class="muted">横轴是今天的 24 小时，纵轴是这一小时计划执行的次数。鼠标移到线上会显示该小时的次数。</div>
      <div class="quad" style="margin-top:12px">${kpi("blue", total, "今天计划次数")}${kpi("green", total ? `${String(peakHour).padStart(2, "0")}:00` : "—", "最忙的小时")}${kpi("purple", total ? peak : "—", "最忙小时的次数")}${kpi("orange", (total / 24).toFixed(1), "平均每小时几次")}</div>
      ${hourPlot(hours)}
      <p class="muted">${empty}</p>
      <div class="trio" style="margin-top:12px"><div class="strip"><b>上午 06:00–12:00</b><span>${share(morning)}</span></div><div class="strip"><b>下午 12:00–18:00</b><span>${share(afternoon)}</span></div><div class="strip"><b>晚上 18:00–24:00</b><span>${share(evening)}</span></div></div>
    </section>
    <section class="board" style="margin-top:12px"><b>近 7 日执行次数</b><div class="muted">每根柱占一列，高度按纵轴比较。绿色是成功，红色是失败。鼠标移到柱子上查看当天次数。</div>
      ${weekPlot(data.week || [])}
    </section>
    <div id="chart-tip" class="chart-tip" hidden></div>`;
}
function dashPanel(data) {
  if (state.dashTab === "tasks") return dashTasks(data);
  if (state.dashTab === "nodes") return dashNodes(data);
  if (state.dashTab === "perf") return dashPerf(data);
  if (state.dashTab === "charts") return dashCharts(data);
  return dashOverview(data);
}
function taskStatTable(items) {
  if (!items.length) return `<p class="muted">还没有任务。</p>`;
  const rows = items.map((item) => `<tr data-task-name="${esc(item.name)}">
      <td><button class="linkish" data-open-task="${item.id}" data-task-label="${esc(item.name)}">${esc(item.name)}</button></td>
      <td class="ok-num">${item.success}</td>
      <td class="bad-num">${item.failed}</td>
      <td class="muted">成功 ${item.today_success} · 失败 ${item.today_failed}</td>
      <td>${item.last_status ? pill(item.last_status) : "—"} <span class="muted">${esc(item.last_at || "")}</span></td>
      <td><button class="btn small" data-open-task="${item.id}" data-task-label="${esc(item.name)}">执行记录</button>${item.last_run_id ? ` <button class="btn small" data-log="${item.last_run_id}">最近日志</button>` : ""}</td>
    </tr>`).join("");
  return `<table><thead><tr><th>任务</th><th>成功</th><th>失败</th><th>今日</th><th>最近一次</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
}
function bindDashboard() {
  const find = document.getElementById("task-find");
  const apply = () => {
    const keyword = (find.value || "").trim().toLowerCase();
    state.taskStatQuery = find.value;
    document.querySelectorAll("[data-task-name]").forEach((row) => {
      row.hidden = !!keyword && !row.dataset.taskName.toLowerCase().includes(keyword);
    });
  };
  if (find) {
    find.oninput = apply;
    apply();
  }
  document.querySelectorAll("[data-open-task]").forEach((button) => {
    button.onclick = () => openTaskRuns(button.dataset.openTask, button.dataset.taskLabel);
  });
  document.querySelectorAll("#content [data-log]").forEach((button) => {
    button.onclick = () => showLog(button.dataset.log);
  });
  const tip = document.getElementById("chart-tip");
  document.querySelectorAll("[data-tip]").forEach((node) => {
    node.onmouseenter = node.onmousemove = (event) => {
      if (!tip) return;
      tip.hidden = false;
      tip.textContent = node.dataset.tip;
      tip.style.left = `${event.clientX}px`;
      tip.style.top = `${event.clientY - 12}px`;
    };
    node.onmouseleave = () => { if (tip) tip.hidden = true; };
  });
}
function openTaskRuns(id, name) {
  if (!state.me.permissions.includes("logs")) {
    toast("没有执行记录权限", false);
    return;
  }
  state.logTaskId = String(id);
  state.logTaskName = name || "";
  state.logStatus = "";
  state.logFrom = "";
  state.logTo = "";
  state.logPage = 1;
  go("logs");
}
function meter(label, value) {
  return `<div style="margin-top:8px"><div class="row" style="justify-content:space-between"><span>${label}</span><span>${value}%</span></div><div class="meter"><b style="width:${Math.max(0, Math.min(100, value))}%"></b></div></div>`;
}
function table(heads, rows) {
  if (!rows.length) return `<p class="muted">这里还是空的。</p>`;
  return `<table><thead><tr>${heads.map((item) => `<th>${item}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}
function taskTable(items) {
  state.taskItems = items;
  if (!items.length) return `<p class="muted">这里还是空的。</p>`;
  return `<div class="task-list">${items.map((item) => {
    const lastCost = spent(item.last_started_at, item.last_finished_at);
    return `<article class="task-card">
    <div><b>${esc(item.name)}</b> ${pill(item.last_status)}<div class="muted">${esc(item.project_name || "未绑定项目")} · ${esc(item.command)}</div>${lastCost ? `<div class="muted">最近时长 ${esc(lastCost)}</div>` : ""}</div>
    <div><div class="muted">调度</div>${pill(item.schedule_type)}<div class="muted">下次 ${esc(item.next_run_at || "—")}</div></div>
    <div class="row">
      <button class="btn small primary" data-run="${item.id}">运行</button>
      <button class="btn small" data-runs="${item.id}" data-task-label="${esc(item.name)}">执行记录</button>
      ${item.last_run_id ? `<button class="btn small" data-log="${item.last_run_id}">最近日志</button>` : ""}
      <button class="btn small" data-edit="${item.id}">编辑</button>
      <button class="btn small" data-toggle="${item.id}">${item.enabled ? "暂停" : "启用"}</button>
      <button class="btn small danger" data-del="${item.id}">删除</button>
    </div>
  </article>`;
  }).join("")}</div>`;
}
function bindTasks() {
  document.querySelectorAll("[data-run]").forEach((button) => button.onclick = async () => { const data = await api(`/api/tasks/${button.dataset.run}/run`, { method: "POST", body: {} }); toast("已开始，记录 " + data.run_id); showLog(data.run_id); });
  document.querySelectorAll("[data-runs]").forEach((button) => button.onclick = () => openTaskRuns(button.dataset.runs, button.dataset.taskLabel));
  document.querySelectorAll("[data-log]").forEach((button) => button.onclick = () => showLog(button.dataset.log));
  document.querySelectorAll("[data-edit]").forEach((button) => button.onclick = () => taskDialog(state.taskItems.find((item) => item.id === Number(button.dataset.edit))));
  document.querySelectorAll("[data-toggle]").forEach((button) => button.onclick = async () => { await api(`/api/tasks/${button.dataset.toggle}/toggle`, { method: "POST", body: {} }); go("tasks"); });
  document.querySelectorAll("[data-del]").forEach((button) => button.onclick = async () => { if (await confirmBox("删除这个任务？")) { await api(`/api/tasks/${button.dataset.del}`, { method: "DELETE" }); go("tasks"); } });
}
const CRON_FIELDS = [
  { label: "分钟", unit: "分钟", min: 0, max: 59 },
  { label: "小时", unit: "小时", min: 0, max: 23 },
  { label: "日", unit: "日", min: 1, max: 31 },
  { label: "月份", unit: "月", min: 1, max: 12 },
  { label: "周", unit: "周", min: 0, max: 6, names: ["日", "一", "二", "三", "四", "五", "六"] },
];
function cronFieldState(token, field) {
  const text = (token || "*").trim().replace(/\b7\b/g, "0");
  const spare = { from: field.min, to: Math.min(field.min + 1, field.max), start: field.min, every: 1, values: [field.min] };
  if (text === "*") return { type: "every", ...spare };
  const step = text.match(/^(\*|\d+)\/(\d+)$/);
  if (step) return { type: "step", ...spare, start: step[1] === "*" ? field.min : Number(step[1]), every: Number(step[2]) };
  const range = text.match(/^(\d+)-(\d+)$/);
  if (range) return { type: "range", ...spare, from: Number(range[1]), to: Number(range[2]) };
  const bits = text.split(",");
  if (bits.every((part) => /^\d+$/.test(part))) {
    const values = bits.map(Number).filter((item) => item >= field.min && item <= field.max);
    return { type: "specify", ...spare, values: values.length ? values : [field.min] };
  }
  return { type: "specify", ...spare };
}
function cronFieldText(state, field) {
  if (state.type === "every") return "*";
  if (state.type === "range") {
    const from = Math.max(field.min, Math.min(state.from, state.to));
    const to = Math.min(field.max, Math.max(state.from, state.to));
    return from === to ? String(from) : `${from}-${to}`;
  }
  if (state.type === "step") {
    const every = Math.max(1, Number(state.every) || 1);
    const start = Math.max(field.min, Math.min(field.max, Number(state.start) || field.min));
    return start === field.min ? `*/${every}` : `${start}/${every}`;
  }
  const values = [...new Set(state.values)].filter((item) => item >= field.min && item <= field.max).sort((a, b) => a - b);
  return values.length ? values.join(",") : String(field.min);
}
function cronEditor(expr) {
  const parts = (expr || "* * * * *").trim().split(/\s+/);
  while (parts.length < 5) parts.push("*");
  return `<div class="cron" id="cron-editor">
    <div class="cron-bar"><input id="cron_expr" readonly value="${esc(parts.slice(0, 5).join(" "))}"><button type="button" class="btn" id="cron-open">选择</button></div>
    <div class="cron-pop" id="cron-pop" hidden>
      <div class="cron-tabs">${CRON_FIELDS.map((field, index) => `<button type="button" data-cron-tab="${index}" class="${index === 0 ? "on" : ""}">${field.label}</button>`).join("")}</div>
      <div id="cron-pane"></div>
    </div>
    <p class="muted">分 时 日 月 周。调度按分钟触发，没有秒。</p>
    <div id="preview" class="muted"></div>
  </div>`;
}
function bindCronEditor() {
  const root = document.getElementById("cron-editor");
  if (!root) return;
  const parts = (document.getElementById("cron_expr").value || "* * * * *").trim().split(/\s+/);
  const states = CRON_FIELDS.map((field, index) => cronFieldState(parts[index], field));
  let tab = 0;
  const write = () => {
    const expr = states.map((state, index) => cronFieldText(state, CRON_FIELDS[index])).join(" ");
    document.getElementById("cron_expr").value = expr;
    const preview = root.querySelector("#preview");
    api("/api/cron/preview", { method: "POST", body: { expr } }).then((data) => { preview.textContent = "接下来：" + data.times.join("，"); }).catch((error) => { preview.textContent = error.message; });
  };
  const paint = () => {
    const field = CRON_FIELDS[tab];
    const state = states[tab];
    const boxes = [];
    for (let number = field.min; number <= field.max; number += 1) {
      const title = field.names ? field.names[number] : String(number);
      boxes.push(`<label class="cron-box"><input type="checkbox" data-value="${number}" ${state.values.includes(number) ? "checked" : ""}> ${title}</label>`);
    }
    const choice = (type, html) => `<label class="cron-choice"><input type="radio" name="cron-type" value="${type}" ${state.type === type ? "checked" : ""}> ${html}</label>`;
    root.querySelector("#cron-pane").innerHTML = `
      ${choice("every", `每${field.unit} <span class="muted">允许的通配符 , - * /</span>`)}
      ${choice("range", `周期从 <input type="number" data-bound="from" min="${field.min}" max="${field.max}" value="${state.from}"> - <input type="number" data-bound="to" min="${field.min}" max="${field.max}" value="${state.to}"> ${field.unit}`)}
      ${choice("step", `从 <input type="number" data-bound="start" min="${field.min}" max="${field.max}" value="${state.start}"> ${field.unit}开始，每 <input type="number" data-bound="every" min="1" max="${Math.max(1, field.max - field.min)}" value="${state.every}"> ${field.unit}执行一次`)}
      ${choice("specify", "指定")}
      <div class="cron-grid">${boxes.join("")}</div>`;
    root.querySelectorAll("[data-cron-tab]").forEach((button) => button.classList.toggle("on", Number(button.dataset.cronTab) === tab));
    const choose = (type) => {
      state.type = type;
      const radio = root.querySelector(`input[name=cron-type][value="${type}"]`);
      if (radio) radio.checked = true;
      write();
    };
    root.querySelectorAll("input[name=cron-type]").forEach((input) => input.onchange = () => choose(input.value));
    root.querySelectorAll("[data-bound]").forEach((input) => input.oninput = () => {
      state[input.dataset.bound] = Number(input.value);
      choose(input.dataset.bound === "start" || input.dataset.bound === "every" ? "step" : "range");
    });
    root.querySelectorAll(".cron-box input").forEach((input) => input.onchange = () => {
      const checked = [...root.querySelectorAll(".cron-box input:checked")].map((item) => Number(item.dataset.value));
      if (!checked.length) input.checked = true;
      state.values = checked.length ? checked : [Number(input.dataset.value)];
      choose("specify");
    });
  };
  root.querySelectorAll("[data-cron-tab]").forEach((button) => button.onclick = () => { tab = Number(button.dataset.cronTab); paint(); });
  document.getElementById("cron-open").onclick = () => {
    const pop = document.getElementById("cron-pop");
    pop.hidden = !pop.hidden;
    if (!pop.hidden) paint();
  };
  write();
}
function taskDialog(task = {}) {
  const [num, unit] = splitInterval(task.interval_sec);
  const projects = state.cache.projects || [];
  const envs = state.cache.envs || [];
  const nodes = state.cache.nodes || [];
  const others = (state.cache.tasks || []).filter((item) => item.id !== task.id);
  modal(`<h3>${task.id ? "编辑任务" : "新建任务"}</h3>
    <label class="field"><span>名称</span><input id="name" value="${esc(task.name || "")}"></label>
    <label class="field"><span>说明</span><input id="description" value="${esc(task.description || "")}"></label>
    <div class="row"><label class="field" style="flex:1"><span>项目</span><select id="project_id">${options(projects, task.project_id)}</select></label>
    <label class="field" style="flex:1"><span>环境</span><select id="env_id">${options(envs, task.env_id, "跟随项目")}</select></label></div>
    <label class="field"><span>命令。工作目录是项目的工作路径，python 会优先用所选环境</span><input id="command" value="${esc(task.command || "python main.py")}"></label>
    <div class="row"><label class="field"><span>调度</span><select id="schedule_type">${scheduleOptions(task.schedule_type || "manual")}</select></label>
    <label class="field" id="interval-box"><span>间隔</span><span class="row"><input id="interval_num" type="number" value="${num}" style="width:90px"><select id="interval_unit"><option value="1" ${unit === 1 ? "selected" : ""}>秒</option><option value="60" ${unit === 60 ? "selected" : ""}>分钟</option><option value="3600" ${unit === 3600 ? "selected" : ""}>小时</option><option value="86400" ${unit === 86400 ? "selected" : ""}>天</option></select></span></label></div>
    ${cronEditor(task.cron_expr || "0 9 * * 1-5")}
    <label class="field" id="once-box"><span>一次性时间，或间隔任务的首次时间</span><input id="run_at" type="datetime-local" value="${esc((task.run_at || "").replace(" ", "T").slice(0, 16))}"></label>
    <label class="field"><span>依赖任务，按住 Ctrl 多选。依赖的最近一次必须成功</span><select id="depends_on" multiple size="4">${others.map((item) => `<option value="${item.id}" ${(task.depends_on || []).includes(item.id) ? "selected" : ""}>${esc(item.name)}</option>`).join("")}</select></label>
    <div class="row"><label class="field"><span>超时秒，0 为不限制</span><input id="timeout_sec" type="number" value="${task.timeout_sec || 0}"></label>
    <label class="field"><span>失败重试</span><input id="retry" type="number" value="${task.retry || 0}"></label>
    <label class="field"><span>最大并发</span><input id="max_instances" type="number" value="${task.max_instances || 1}"></label>
    <label class="field"><span>节点</span><select id="node_id">${options(nodes, task.node_id, "本机")}</select></label></div>
    <label class="row"><input type="checkbox" id="enabled" ${task.enabled !== 0 ? "checked" : ""}> 启用</label>
    <div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">保存</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  const applySchedule = () => {
    const type = val("schedule_type");
    document.getElementById("interval-box").hidden = type !== "interval";
    document.getElementById("cron-editor").hidden = type !== "cron";
    document.getElementById("once-box").hidden = type !== "once" && type !== "interval";
  };
  document.getElementById("schedule_type").onchange = applySchedule;
  applySchedule();
  bindCronEditor();
  document.getElementById("save").onclick = async () => {
    const depends = [...document.getElementById("depends_on").selectedOptions].map((item) => Number(item.value));
    const body = { name: val("name"), description: val("description"), project_id: val("project_id") || null, env_id: val("env_id") || null, command: val("command"), schedule_type: val("schedule_type"), interval_sec: Number(val("interval_num") || 0) * Number(val("interval_unit") || 1), cron_expr: val("cron_expr"), run_at: val("run_at"), depends_on: depends, timeout_sec: Number(val("timeout_sec") || 0), retry: Number(val("retry") || 0), max_instances: Number(val("max_instances") || 1), node_id: val("node_id") || null, enabled: checked("enabled") };
    try {
      await api(task.id ? `/api/tasks/${task.id}` : "/api/tasks", { method: task.id ? "PUT" : "POST", body });
      closeModal(); toast("任务已保存"); go("tasks");
    } catch (error) { toast(error.message, false); }
  };
}

const SOURCE_LABELS = { empty: "空白模板", folder: "绑定本机目录", git: "Git 仓库", zip: "上传 ZIP" };
function projectDraft() {
  return {
    name: val("name"),
    description: val("description"),
    tags: val("tags"),
    env_id: val("env_id"),
    source_type: val("source_type") || "empty",
    template: val("template") || "hello",
    path: val("path"),
    workdir: val("workdir"),
    git_url: val("git_url"),
    git_branch: val("git_branch") || "main",
    git_username: val("git_username"),
    git_password: val("git_password"),
    git_interval_sec: val("git_interval_sec") || "0",
  };
}
function projectDialog(project = {}, draft = null) {
  const editing = !!project.id;
  const name = draft ? draft.name : (project.name || "");
  const description = draft ? draft.description : (project.description || "");
  const tags = draft ? draft.tags : (project.tags || "");
  const envId = draft ? draft.env_id : project.env_id;
  const sourceType = draft ? draft.source_type : (project.source_type || "empty");
  const template = draft ? draft.template : "hello";
  const folderPath = draft ? draft.path : (project.path || "");
  const workdir = draft ? draft.workdir : (project.workdir || "");
  const gitUrl = draft ? draft.git_url : (project.git_url || "");
  const gitBranch = draft ? (draft.git_branch || "main") : (project.git_branch || "main");
  const gitUsername = draft ? draft.git_username : (project.git_username || "");
  const gitPassword = draft ? draft.git_password : "";
  const gitInterval = draft ? draft.git_interval_sec : (project.git_interval_sec || 0);
  const picked = (value, current) => value === current ? "selected" : "";
  const sourceLabel = SOURCE_LABELS[sourceType] || sourceType || "未知";
  const sourceCreate = `<label class="field"><span>来源</span><select id="source_type"><option value="empty" ${picked("empty", sourceType)}>空白模板</option><option value="folder" ${picked("folder", sourceType)}>绑定本机目录</option><option value="git" ${picked("git", sourceType)}>Git 仓库</option></select></label>
    <label class="field" id="tpl"><span>模板</span><select id="template"><option value="hello" ${picked("hello", template)}>示例脚本</option><option value="blank" ${picked("blank", template)}>空脚本</option><option value="fetch" ${picked("fetch", template)}>网页采集</option><option value="browser" ${picked("browser", template)}>Playwright 骨架</option></select></label>
    <div id="folder" hidden><label class="field"><span>目录</span><span class="row"><input id="path" style="flex:1" value="${esc(folderPath)}"><button class="btn" id="browse" type="button">浏览</button></span></label></div>
    <div id="git" hidden><label class="field"><span>仓库地址</span><input id="git_url" placeholder="https://github.com/user/repo.git" value="${esc(gitUrl)}"></label><div class="row"><input id="git_branch" placeholder="分支" value="${esc(gitBranch)}"><input id="git_username" placeholder="用户名" value="${esc(gitUsername)}"><input id="git_password" type="password" placeholder="密码，可空" value="${esc(gitPassword)}"></div><label class="field"><span>定时拉取，0 表示不自动</span><input id="git_interval_sec" type="number" value="${esc(gitInterval)}"></label></div>`;
  const sourceEdit = `<label class="field"><span>来源</span><input id="source_type_label" value="${esc(sourceLabel)}" readonly><input id="source_type" type="hidden" value="${esc(sourceType)}"></label>
    <label class="field"><span>${sourceType === "folder" ? "绑定目录" : "项目目录"}</span><input id="path" value="${esc(folderPath)}" readonly></label>
    <label class="field"><span>工作路径，相对项目根目录</span><input id="workdir" value="${esc(workdir)}" placeholder="/"></label>
    <div id="git" ${sourceType === "git" ? "" : "hidden"}>
      <label class="field"><span>仓库地址</span><input id="git_url" value="${esc(gitUrl)}" placeholder="https://github.com/user/repo.git"></label>
      <div class="row"><input id="git_branch" value="${esc(gitBranch)}" placeholder="分支"><input id="git_username" value="${esc(gitUsername)}" placeholder="用户名"><input id="git_password" type="password" placeholder="${project.has_git_password ? "已保存，留空不修改，填 - 清除" : "密码，可空"}" value="${esc(gitPassword)}"></div>
      <label class="field"><span>定时拉取秒数，0 表示不自动</span><input id="git_interval_sec" type="number" value="${esc(gitInterval)}"></label>
    </div>
    <p class="muted">来源和项目目录创建后不能改，只能查看。Git 信息和工作路径可以继续调整。</p>`;
  modal(`<h3>${editing ? "编辑项目" : "新建项目"}</h3>
    <label class="field"><span>名称</span><input id="name" value="${esc(name)}"></label>
    <label class="field"><span>说明</span><input id="description" value="${esc(description)}"></label>
    <label class="field"><span>标签，用逗号分隔</span><input id="tags" value="${esc(tags)}"></label>
    <label class="field"><span>环境</span><select id="env_id">${options(state.cache.envs || [], envId)}</select></label>
    ${editing ? sourceEdit : sourceCreate}
    <div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">保存</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  const source = document.getElementById("source_type");
  const applySource = () => {
    if (!source || editing) return;
    document.getElementById("tpl").hidden = source.value !== "empty";
    document.getElementById("folder").hidden = source.value !== "folder";
    document.getElementById("git").hidden = source.value !== "git";
  };
  if (source && !editing) {
    source.onchange = applySource;
    applySource();
  }
  const browse = document.getElementById("browse");
  if (browse) browse.onclick = () => {
    const current = projectDraft();
    const restore = () => projectDialog(project, current);
    pickFolder((chosen) => {
      current.path = chosen;
      current.source_type = "folder";
      projectDialog(project, current);
    }, restore, current.path || "");
  };
  document.getElementById("save").onclick = async () => {
    const body = {
      name: val("name"),
      description: val("description"),
      tags: val("tags"),
      env_id: val("env_id") || null,
      workdir: val("workdir"),
      git_url: val("git_url"),
      git_branch: val("git_branch"),
      git_username: val("git_username"),
      git_password: val("git_password"),
      git_interval_sec: Number(val("git_interval_sec") || 0),
    };
    if (!editing) {
      body.source_type = val("source_type");
      body.template = val("template");
      body.path = val("path");
    }
    try {
      const data = await api(editing ? `/api/projects/${project.id}` : "/api/projects", { method: editing ? "PUT" : "POST", body });
      closeModal();
      toast(data.warning || "项目已保存", !data.warning);
      go("projects");
    } catch (error) {
      toast(error.message, false);
    }
  };
}
function uploadDialog() {
  modal(`<h3>上传 ZIP</h3><label class="field"><span>项目名称</span><input id="name"></label><input type="file" id="file" accept=".zip"><div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">上传</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  document.getElementById("save").onclick = async () => {
    const file = document.getElementById("file").files[0];
    if (!file) return toast("请选择 ZIP", false);
    const body = new FormData();
    body.append("file", file); body.append("name", val("name"));
    try { await api("/api/projects/upload", { method: "POST", body }); closeModal(); go("projects"); }
    catch (error) { toast(error.message, false); }
  };
}
function joinDir(parent, name) {
  if (!parent) return name;
  const sep = parent.includes("\\") ? "\\" : "/";
  return parent.replace(/[\\/]+$/, "") + sep + name;
}
async function pickFolder(onPick, onCancel, path = "") {
  const data = await api("/api/fs?path=" + encodeURIComponent(path));
  const dismiss = onCancel || closeModal;
  modal(`<h3>选择目录</h3><p class="muted">${esc(data.path || "此电脑")}</p><div class="tree">${data.parent !== null ? `<button data-dir="${esc(data.parent)}">..</button>` : ""}${data.dirs.map((name) => `<button data-dir="${esc(joinDir(data.path, name))}">${esc(name)}</button>`).join("")}</div><div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="use" ${data.path ? "" : "disabled"}>使用此目录</button></div>`, true, dismiss);
  document.getElementById("cancel").onclick = dismiss;
  document.getElementById("use").onclick = () => onPick(data.path);
  document.querySelectorAll("[data-dir]").forEach((button) => button.onclick = () => pickFolder(onPick, onCancel, button.dataset.dir));
}
function bindProjects() {
  document.querySelectorAll("[data-files]").forEach((button) => button.onclick = () => { state.editing = { type: "files", id: Number(button.dataset.files) }; go("projects"); });
  document.querySelectorAll("[data-edit-project]").forEach((button) => button.onclick = () => projectDialog(state.cache.projects.find((item) => item.id === Number(button.dataset.editProject))));
  document.querySelectorAll("[data-sync]").forEach((button) => button.onclick = async () => { try { const data = await api(`/api/projects/${button.dataset.sync}/sync`, { method: "POST", body: {} }); toast(data.message || "已同步"); } catch (error) { toast(error.message, false); } });
  document.querySelectorAll("[data-project-pip]").forEach((button) => button.onclick = () => {
    const project = (state.cache.projects || []).find((item) => item.id === Number(button.dataset.projectPip));
    if (!project?.env_id) return toast("请先编辑项目，为它选择环境", false);
    pipDialog(project.env_id, project.id);
  });
  document.querySelectorAll("[data-del-project]").forEach((button) => button.onclick = async () => { if (await confirmBox("删除项目记录？绑定的外部目录不会被删掉。")) { await api(`/api/projects/${button.dataset.delProject}`, { method: "DELETE" }); go("projects"); } });
}
async function projectFiles(id) {
  const [treeData, project] = await Promise.all([api(`/api/projects/${id}/tree`), api("/api/projects")]);
  const current = project.items.find((item) => item.id === id);
  state.files = treeData.items;
  state.openPath = "";
  state.fileReq = 0;
  document.getElementById("content").innerHTML = `
    <div class="row" style="margin-bottom:10px"><button class="btn" id="back">返回</button><b>${esc(current?.name || "")}</b><input id="find" placeholder="搜索文件内容"><button class="btn" id="search">搜索</button><button class="btn" id="new">新建文件</button></div>
    <div class="split"><div class="card tree" id="tree"></div><div class="card"><div class="row"><span id="filepath" class="muted">选择左侧文件</span><button class="btn primary" id="save">保存</button></div><div id="hits"></div><div class="codebox"><pre class="gutter" id="gutter">1</pre><textarea id="code" spellcheck="false"></textarea></div></div></div>`;
  const treeBox = document.getElementById("tree");
  treeBox.onclick = (event) => {
    const button = event.target.closest("button[data-path]");
    if (!button || !treeBox.contains(button)) return;
    const path = button.getAttribute("data-path") || "";
    if (path) openFile(id, path);
  };
  document.getElementById("back").onclick = () => { state.editing = null; state.openPath = ""; go("projects"); };
  document.getElementById("code").oninput = updateGutter;
  document.getElementById("code").onscroll = syncGutterScroll;
  document.getElementById("save").onclick = saveOpenFile;
  document.getElementById("search").onclick = async () => {
    const data = await api(`/api/projects/${id}/search?q=${encodeURIComponent(val("find"))}`);
    document.getElementById("hits").innerHTML = data.items.slice(0, 20).map((item) => `<button class="btn small" data-hit="${esc(item.path)}">${esc(item.path)}:${item.line}</button>`).join(" ") || `<span class="muted">没有匹配</span>`;
    document.querySelectorAll("#hits [data-hit]").forEach((button) => button.onclick = () => openFile(id, button.getAttribute("data-hit") || ""));
  };
  document.getElementById("new").onclick = () => newProjectFile(id);
  drawTree();
}
function defaultFileContent(path) {
  const name = String(path || "").replace(/\\/g, "/").split("/").pop() || "";
  if (name.toLowerCase().endsWith(".py")) {
    return "# -*- coding: utf-8 -*-\n\ndef main():\n    print(\"hello\")\n\n\nif __name__ == \"__main__\":\n    main()\n";
  }
  return "";
}
function newProjectFile(id) {
  modal(`<h3>新建文件</h3>
    <label class="field"><span>相对路径，例如 main.py 或 spider/run.py</span><input id="new_path" value="main.py" placeholder="main.py"></label>
    <p class="muted">可带目录，中间文件夹会自动创建。</p>
    <div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="ok">创建</button></div>`);
  const input = document.getElementById("new_path");
  input.focus();
  input.select();
  document.getElementById("cancel").onclick = closeModal;
  const submit = async () => {
    const path = val("new_path").trim().replace(/\\/g, "/").replace(/^\/+/, "");
    if (!path) return toast("请填写文件路径", false);
    if (path.includes("..")) return toast("路径不能包含 ..", false);
    try {
      await api(`/api/projects/${id}/file`, { method: "PUT", body: { path, content: defaultFileContent(path) } });
      closeModal();
      toast("文件已创建");
      const tree = await api(`/api/projects/${id}/tree`);
      state.files = tree.items;
      drawTree();
      await openFile(id, path);
    } catch (error) {
      toast(error.message || "创建失败", false);
    }
  };
  document.getElementById("ok").onclick = submit;
  input.onkeydown = (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      submit();
    }
  };
}
function drawTree(activePath = state.openPath || "") {
  const root = document.getElementById("tree");
  if (!root) return;
  root.innerHTML = state.files.map((item) => {
    const on = item.path === activePath ? " on" : "";
    return `<button type="button" class="${on.trim()}" data-path="${esc(item.path)}" title="${esc(item.path)}">${esc(item.path)}</button>`;
  }).join("") || `<p class="muted">目录是空的</p>`;
}
function syncGutterScroll() {
  const code = document.getElementById("code");
  const gutter = document.getElementById("gutter");
  if (code && gutter) gutter.scrollTop = code.scrollTop;
}
async function openFile(id, path) {
  path = String(path || "").trim();
  if (!path || !id) return;
  const req = (state.fileReq = (state.fileReq || 0) + 1);
  const filepath = document.getElementById("filepath");
  const code = document.getElementById("code");
  if (!filepath || !code) return;
  drawTree(path);
  filepath.textContent = `加载中… ${path}`;
  code.value = "";
  updateGutter();
  try {
    const data = await api(`/api/projects/${id}/file?path=${encodeURIComponent(path)}`);
    if (req !== state.fileReq) return;
    state.openPath = data.path;
    filepath.textContent = data.path;
    code.value = data.content ?? "";
    code.scrollTop = 0;
    updateGutter();
    syncGutterScroll();
    drawTree(data.path);
    code.focus({ preventScroll: true });
  } catch (error) {
    if (req !== state.fileReq) return;
    filepath.textContent = path;
    code.value = "";
    updateGutter();
    toast(error.message || "打开失败", false);
  }
}
function updateGutter() {
  const code = document.getElementById("code");
  const gutter = document.getElementById("gutter");
  if (!code || !gutter) return;
  const lines = Math.max(1, code.value.split("\n").length);
  gutter.textContent = Array.from({ length: lines }, (_, index) => index + 1).join("\n");
  syncGutterScroll();
}
async function saveOpenFile() {
  if (!state.openPath) return toast("请先选择或新建一个文件", false);
  try {
    await api(`/api/projects/${state.editing.id}/file`, { method: "PUT", body: { path: state.openPath, content: document.getElementById("code").value } });
    toast("已写入磁盘");
  } catch (error) {
    toast(error.message || "保存失败", false);
  }
}
function bindEnvs() {
  document.querySelectorAll("[data-pip]").forEach((button) => button.onclick = () => pipDialog(Number(button.dataset.pip)));
  document.querySelectorAll("[data-pkgs]").forEach((button) => button.onclick = () => showPackages(Number(button.dataset.pkgs)));
  document.querySelectorAll("[data-shell]").forEach((button) => button.onclick = () => shellDialog(Number(button.dataset.shell)));
  document.querySelectorAll("[data-del-env]").forEach((button) => button.onclick = async () => { if (await confirmBox("删除这个环境？虚拟环境目录会一起删除。")) { await api(`/api/envs/${button.dataset.delEnv}`, { method: "DELETE" }); go("envs"); } });
}
function envDialog() {
  modal(`<h3>新建环境</h3>
    <label class="field"><span>名称</span><input id="name"></label>
    <label class="field"><span>Python</span><select id="python_path">${(state.cache.pythons || []).map((item) => `<option>${esc(item)}</option>`).join("")}</select></label>
    <label class="row"><input type="checkbox" id="make_venv" checked> 创建虚拟环境</label>
    <label class="field"><span>镜像。内网访问不了公网时选自定义，或创建后用离线包安装</span><select id="pip_index">${MIRRORS.map((item) => `<option value="${item[1]}">${item[0]}</option>`).join("")}<option value="custom">自定义内网镜像</option></select></label>
    <input id="pip_custom" placeholder="http://内网地址/simple" hidden>
    <label class="field"><span>顺便安装，一行一个。离线环境留空</span><textarea id="packages" rows="4" placeholder="requests"></textarea></label>
    <div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">创建</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  const index = document.getElementById("pip_index");
  const custom = document.getElementById("pip_custom");
  index.onchange = () => { custom.hidden = index.value !== "custom"; };
  document.getElementById("save").onclick = async () => {
    let pipIndex = val("pip_index");
    if (pipIndex === "custom") pipIndex = val("pip_custom").trim();
    if (!pipIndex) return toast("请填写内网镜像地址", false);
    try {
      const data = await api("/api/envs", { method: "POST", body: { name: val("name"), python_path: val("python_path"), make_venv: checked("make_venv"), pip_index: pipIndex, packages: val("packages") } });
      closeModal(); watchJob(data.job_id);
    } catch (error) { toast(error.message, false); }
  };
}
function envPython(env) {
  if (!env) return "";
  if (env.venv_path) {
    const root = String(env.venv_path).replace(/[\\/]+$/, "");
    return root + (root.includes("\\") ? "\\Scripts\\python.exe" : "/bin/python");
  }
  return env.python_path || "";
}
function pipDialog(id, projectId = null, draft = null) {
  const env = (state.cache.envs || []).find((item) => item.id === Number(id)) || { id, name: "所选环境", pip_index: "" };
  const python = envPython(env);
  const chosen = draft?.pip_index || "";
  const stored = env.pip_index || MIRRORS[0][1];
  const known = (value) => MIRRORS.some((item) => item[1] === value);
  let mirrorValue = "custom";
  let customValue = draft?.pip_custom || "";
  if (chosen === "custom") mirrorValue = "custom";
  else if (known(chosen)) mirrorValue = chosen;
  else if (!chosen && known(stored)) mirrorValue = stored;
  else customValue = customValue || chosen || stored;
  const source = draft?.source || "offline";
  modal(`<h3>在「${esc(env.name)}」中安装插件</h3>
    <p class="muted">只安装到这个环境。内网访问不了公网时，用离线目录或上传安装包，安装过程不会访问外网。</p>
    <p class="muted">解释器：${esc(python || "未设置")}</p>
    <label class="field"><span>来源</span><select id="pip_source">
      <option value="offline" ${source === "offline" ? "selected" : ""}>离线目录</option>
      <option value="upload" ${source === "upload" ? "selected" : ""}>上传离线包</option>
      <option value="mirror" ${source === "mirror" ? "selected" : ""}>镜像</option>
    </select></label>
    <div id="offline-box"><label class="field"><span>离线目录</span><span class="row"><input id="offline_path" style="flex:1" value="${esc(draft?.offline_path || "")}"><button class="btn" id="browse-offline" type="button">浏览</button></span></label>
      <p class="muted">在有网的电脑上执行 pip download -d 目录 包名，把整个目录拷进来再选择。依赖包也要放在同一目录。插件名留空则安装目录里的全部包。</p></div>
    <div id="upload-box" hidden><label class="field"><span>whl、tar.gz、zip，可多选</span><input id="wheel_files" type="file" multiple accept=".whl,.gz,.tgz,.zip"></label></div>
    <div id="mirror-box" hidden>
      <label class="field"><span>镜像</span><select id="pip_index">${MIRRORS.map((item) => `<option value="${item[1]}" ${item[1] === mirrorValue ? "selected" : ""}>${item[0]}</option>`).join("")}<option value="custom" ${mirrorValue === "custom" ? "selected" : ""}>自定义内网镜像</option></select></label>
      <input id="pip_custom" placeholder="http://内网地址/simple" value="${esc(customValue)}">
    </div>
    <label class="field"><span>插件，一行一个。离线安装时可留空</span><textarea id="packages" rows="5" placeholder="requests&#10;pandas==2.2.3">${esc(draft?.packages || "")}</textarea></label>
    <div class="actions">${projectId ? `<button class="btn" id="from-req">填入 requirements.txt</button>` : ""}<button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">安装到此环境</button></div>`);
  const applySource = () => {
    const current = val("pip_source");
    document.getElementById("offline-box").hidden = current !== "offline";
    document.getElementById("upload-box").hidden = current !== "upload";
    document.getElementById("mirror-box").hidden = current !== "mirror";
  };
  document.getElementById("pip_source").onchange = applySource;
  applySource();
  const index = document.getElementById("pip_index");
  const custom = document.getElementById("pip_custom");
  const applyIndex = () => { if (custom) custom.hidden = index.value !== "custom"; };
  if (index) { index.onchange = applyIndex; applyIndex(); }
  document.getElementById("cancel").onclick = closeModal;
  const browse = document.getElementById("browse-offline");
  if (browse) browse.onclick = () => {
    const current = { source: val("pip_source"), pip_index: val("pip_index"), pip_custom: val("pip_custom"), offline_path: val("offline_path"), packages: val("packages") };
    const restore = () => pipDialog(id, projectId, current);
    pickFolder((chosen) => { current.offline_path = chosen; current.source = "offline"; pipDialog(id, projectId, current); }, restore, current.offline_path || "");
  };
  const fromReq = document.getElementById("from-req");
  if (fromReq) fromReq.onclick = async () => {
    try {
      const data = await api(`/api/projects/${projectId}/file?path=${encodeURIComponent("requirements.txt")}`);
      document.getElementById("packages").value = data.content || "";
      if (!String(data.content || "").trim()) toast("requirements.txt 是空的", false);
    } catch (error) { toast(error.message || "项目里没有 requirements.txt", false); }
  };
  document.getElementById("save").onclick = async () => {
    const source = val("pip_source");
    const packages = val("packages").trim();
    try {
      if (source === "upload") {
        const input = document.getElementById("wheel_files");
        if (!input.files.length) return toast("请选择离线包", false);
        const body = new FormData();
        body.append("source", "upload");
        body.append("packages", packages);
        for (const file of input.files) body.append("files", file);
        const data = await api(`/api/envs/${id}/pip`, { method: "POST", body });
        closeModal(); watchJob(data.job_id);
        return;
      }
      if (source === "offline") {
        if (!val("offline_path").trim()) return toast("请选择离线目录", false);
        const data = await api(`/api/envs/${id}/pip`, { method: "POST", body: { source: "offline", packages, offline_path: val("offline_path") } });
        closeModal(); watchJob(data.job_id);
        return;
      }
      let pipIndex = val("pip_index");
      if (pipIndex === "custom") pipIndex = val("pip_custom").trim();
      if (!pipIndex.startsWith("http://") && !pipIndex.startsWith("https://")) return toast("请填写镜像地址", false);
      if (!packages) return toast("请填写要安装的插件", false);
      const data = await api(`/api/envs/${id}/pip`, { method: "POST", body: { source: "mirror", packages, pip_index: pipIndex } });
      closeModal(); watchJob(data.job_id);
    } catch (error) { toast(error.message, false); }
  };
}
async function watchJob(id) {
  modal(`<h3>执行日志</h3><pre class="log" id="joblog"></pre><div class="actions"><button class="btn" id="close">关闭</button></div>`);
  document.getElementById("close").onclick = () => { closeModal(); go("envs"); };
  const tick = async () => {
    const data = await api(`/api/jobs/${id}`);
    const box = document.getElementById("joblog");
    if (!box) return;
    box.textContent = data.job.log || "";
    box.scrollTop = box.scrollHeight;
    if (data.job.status === "running") setTimeout(tick, 1000);
  };
  tick();
}
async function showPackages(id) {
  const data = await api(`/api/envs/${id}/packages`);
  modal(`<h3>已安装的插件</h3><p class="muted">${esc(data.python)}</p><pre class="log">${esc(data.items.map((item) => item.name + "  " + item.version).join("\n") || "这个环境里还没有插件")}</pre><div class="actions"><button class="btn" id="close">关闭</button></div>`);
  document.getElementById("close").onclick = closeModal;
}
function shellDialog(id) {
  modal(`<h3>在环境里执行一条命令</h3><input id="command" placeholder="python -V"><pre class="log" id="out"></pre><div class="actions"><button class="btn ghost" id="cancel">关闭</button><button class="btn primary" id="run">执行</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  document.getElementById("run").onclick = async () => {
    const data = await api(`/api/envs/${id}/exec`, { method: "POST", body: { command: val("command") } });
    document.getElementById("out").textContent = data.output || `退出码 ${data.code}`;
  };
}
async function workflowEditor(id) {
  const list = await api("/api/workflows");
  const wf = list.items.find((item) => item.id === id);
  const [projects, envs] = await Promise.all([api("/api/projects"), api("/api/envs")]);
  state.wf = JSON.parse(JSON.stringify(wf));
  state.links = { projects: projects.items, envs: envs.items };
  document.getElementById("content").innerHTML = `
    <div class="row" style="margin-bottom:10px"><button class="btn" id="back">返回</button><input id="wname" value="${esc(wf.name)}" style="min-width:180px"><button class="btn" id="add">添加脚本节点</button><button class="btn primary" id="save">保存</button><button class="btn" id="run">运行</button></div>
    <div class="split"><div><div class="canvas" id="canvas"></div><p class="muted" id="hint">先点右侧圆点，再点另一个节点左侧圆点，即可连线。没有连线的节点会并行执行。</p></div><div class="card" id="inspector"></div></div>
    <div class="card" style="margin-top:12px"><b>调度与外部调用</b>
      <div class="row"><select id="schedule_type">${scheduleOptions(wf.schedule_type || "manual")}</select>
      <input id="interval_sec" type="number" placeholder="间隔秒" value="${wf.interval_sec || 0}"><label><input type="checkbox" id="enabled" ${wf.enabled ? "checked" : ""}> 启用定时</label></div>
      ${cronEditor(wf.cron_expr || "0 9 * * *")}
      <p>curl -X POST ${esc(location.origin)}/api/hooks/${esc(wf.hook_token)} -H "Content-Type: application/json" -d "{\\"name\\":\\"ScriptTask\\"}"</p>
    </div>
    <div class="card" id="history" style="margin-top:12px"></div>`;
  document.getElementById("back").onclick = () => { state.editing = null; go("workflows"); };
  const applyFlowSchedule = () => { const box = document.getElementById("cron-editor"); if (box) box.hidden = val("schedule_type") !== "cron"; };
  document.getElementById("schedule_type").onchange = applyFlowSchedule;
  applyFlowSchedule();
  bindCronEditor();
  document.getElementById("add").onclick = () => {
    const node = { id: "n" + Math.random().toString(16).slice(2, 8), name: "脚本", x: 40 + state.wf.graph.nodes.length * 30, y: 50, project_id: projects.items[0]?.id || null, env_id: null, mode: "function", script: "main.py", entry: "main", command: "python main.py", timeout_sec: 60, args: [{ name: "name", source: "input", key: "name" }] };
    state.wf.graph.nodes.push(node); state.selected = node.id; drawFlow();
  };
  document.getElementById("save").onclick = saveWorkflow;
  document.getElementById("run").onclick = () => runWorkflow(id);
  drawFlow();
  loadHistory(id);
}
function drawFlow(refreshInspector = true) {
  const canvas = document.getElementById("canvas");
  const edges = state.wf.graph.edges.map((edge) => {
    const a = state.wf.graph.nodes.find((node) => node.id === edge.from);
    const b = state.wf.graph.nodes.find((node) => node.id === edge.to);
    if (!a || !b) return "";
    const x1 = a.x + 190, y1 = a.y + 34, x2 = b.x, y2 = b.y + 34;
    return `<path d="M ${x1} ${y1} C ${(x1 + x2) / 2} ${y1}, ${(x1 + x2) / 2} ${y2}, ${x2} ${y2}" stroke="#d4531c" fill="none" stroke-width="2"/>`;
  }).join("");
  canvas.innerHTML = `<svg>${edges}</svg>` + state.wf.graph.nodes.map((node) => `<article class="wf-node ${state.selected === node.id ? "sel" : ""}" style="left:${node.x}px;top:${node.y}px" data-node="${node.id}"><button class="port in" data-in="${node.id}"></button><b>${esc(node.name)}</b><div class="muted">${esc(node.mode === "function" ? node.script + ":" + node.entry : node.command)}</div><button class="port out" data-out="${node.id}"></button></article>`).join("");
  canvas.querySelectorAll(".wf-node").forEach((node) => {
    node.onpointerdown = (event) => {
      if (event.target.dataset.in || event.target.dataset.out) return;
      state.selected = node.dataset.node;
      const item = state.wf.graph.nodes.find((row) => row.id === state.selected);
      const startX = event.clientX - item.x, startY = event.clientY - item.y;
      const move = (ev) => { item.x = Math.max(0, ev.clientX - startX); item.y = Math.max(0, ev.clientY - startY); drawFlow(false); };
      const up = () => { window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", up);
      inspect();
    };
  });
  canvas.querySelectorAll("[data-out]").forEach((button) => button.onclick = (event) => { event.stopPropagation(); state.linkFrom = button.dataset.out; document.getElementById("hint").textContent = "再点目标节点左侧圆点"; });
  canvas.querySelectorAll("[data-in]").forEach((button) => button.onclick = (event) => {
    event.stopPropagation();
    if (!state.linkFrom || state.linkFrom === button.dataset.in) return;
    const edge = { from: state.linkFrom, to: button.dataset.in };
    if (!state.wf.graph.edges.some((item) => item.from === edge.from && item.to === edge.to)) state.wf.graph.edges.push(edge);
    state.linkFrom = null; drawFlow();
  });
  if (refreshInspector) inspect();
}
function inspect() {
  const node = state.wf.graph.nodes.find((item) => item.id === state.selected);
  const box = document.getElementById("inspector");
  if (!node) { box.innerHTML = `<p class="muted">选中一个节点后，在这里配置入口函数和参数。</p>`; return; }
  box.innerHTML = `<h3>节点属性</h3>
    <label class="field"><span>名称</span><input id="n_name" value="${esc(node.name)}"></label>
    <label class="field"><span>项目</span><select id="n_project">${options(state.links.projects, node.project_id)}</select></label>
    <label class="field"><span>环境</span><select id="n_env">${options(state.links.envs, node.env_id, "跟随项目")}</select></label>
    <label class="field"><span>启动方式</span><select id="n_mode"><option value="function" ${node.mode === "function" ? "selected" : ""}>函数包装运行</option><option value="command" ${node.mode !== "function" ? "selected" : ""}>直接运行命令</option></select></label>
    <label class="field"><span>脚本</span><input id="n_script" value="${esc(node.script || "")}"></label>
    <label class="field"><span>入口函数</span><input id="n_entry" value="${esc(node.entry || "main")}"></label>
    <label class="field"><span>命令</span><input id="n_command" value="${esc(node.command || "")}"></label>
    <label class="field"><span>超时秒</span><input id="n_timeout" type="number" value="${node.timeout_sec || 0}"></label>
    <b>入参</b>
    <div id="args"></div>
    <button class="btn small" id="addarg">添加入参</button>
    <div class="actions"><button class="btn danger" id="delnode">删除节点</button></div>`;
  const drawArgs = () => {
    document.getElementById("args").innerHTML = (node.args || []).map((arg, index) => `<div class="row" data-arg="${index}"><input data-k="name" value="${esc(arg.name || "")}" placeholder="参数名" style="width:90px"><select data-k="source"><option value="input" ${arg.source !== "node" ? "selected" : ""}>运行参数</option><option value="node" ${arg.source === "node" ? "selected" : ""}>上游输出</option></select><input data-k="key" value="${esc(arg.key || "result")}" placeholder="键" style="width:80px"><select data-k="node_id">${options(state.wf.graph.nodes.filter((item) => item.id !== node.id), arg.node_id, "节点")}</select><button class="btn small" data-rm="${index}">×</button></div>`).join("");
    document.querySelectorAll("[data-rm]").forEach((button) => button.onclick = () => { node.args.splice(Number(button.dataset.rm), 1); drawArgs(); });
    document.querySelectorAll("[data-arg] input, [data-arg] select").forEach((input) => input.onchange = () => {
      const arg = node.args[Number(input.closest("[data-arg]").dataset.arg)];
      arg[input.dataset.k] = input.value;
    });
  };
  drawArgs();
  const write = () => { node.name = val("n_name"); node.project_id = val("n_project") || null; node.env_id = val("n_env") || null; node.mode = val("n_mode"); node.script = val("n_script"); node.entry = val("n_entry"); node.command = val("n_command"); node.timeout_sec = Number(val("n_timeout") || 0); drawFlow(); };
  ["n_name", "n_project", "n_env", "n_mode", "n_script", "n_entry", "n_command", "n_timeout"].forEach((id) => document.getElementById(id).onchange = write);
  document.getElementById("addarg").onclick = () => { node.args = node.args || []; node.args.push({ name: "param", source: "input", key: "param" }); drawArgs(); };
  document.getElementById("delnode").onclick = () => { state.wf.graph.nodes = state.wf.graph.nodes.filter((item) => item.id !== node.id); state.wf.graph.edges = state.wf.graph.edges.filter((item) => item.from !== node.id && item.to !== node.id); state.selected = null; drawFlow(); };
}
async function saveWorkflow() {
  state.wf.name = val("wname") || state.wf.name;
  const body = { name: state.wf.name, description: state.wf.description || "", graph: state.wf.graph, schedule_type: val("schedule_type"), cron_expr: val("cron_expr"), interval_sec: Number(val("interval_sec") || 0), enabled: checked("enabled") };
  await api(`/api/workflows/${state.wf.id}`, { method: "PUT", body });
  toast("流程已保存");
}
async function runWorkflow(id) {
  modal(`<h3>运行流程</h3><label class="field"><span>运行参数 JSON，对应入参里的键</span><textarea id="inputs" rows="6">{"name":"ScriptTask"}</textarea></label><div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="go">运行</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  document.getElementById("go").onclick = async () => {
    let inputs = {};
    try { inputs = JSON.parse(val("inputs") || "{}"); } catch { return toast("JSON 格式不对", false); }
    const data = await api(`/api/workflows/${id}/run`, { method: "POST", body: { inputs } });
    closeModal(); toast("已启动流程 " + data.workflow_run_id);
    if (state.editing?.type === "workflow") loadHistory(id);
  };
}
async function loadHistory(id) {
  const data = await api(`/api/workflows/${id}/runs`);
  const box = document.getElementById("history");
  if (!box) return;
  box.innerHTML = `<b>运行历史</b>` + table(["编号", "触发", "状态", "开始", "错误"], data.items.map((item) => [item.id, esc(item.trigger), pill(item.status), esc(item.started_at || ""), esc(item.error || "")]));
}
async function showLog(id) {
  modal(`<h3>执行日志 #${id}</h3><p class="muted" id="runmeta">加载中…</p><pre class="log" id="runlog"></pre><div class="actions"><button class="btn danger" id="stop">停止</button><button class="btn" id="close">关闭</button></div>`);
  let stopped = false;
  document.getElementById("close").onclick = () => { stopped = true; closeModal(); };
  document.getElementById("stop").onclick = () => api(`/api/runs/${id}/stop`, { method: "POST", body: {} });
  const tick = async () => {
    if (stopped) return;
    const [data, detail] = await Promise.all([
      api(`/api/runs/${id}/log`),
      api(`/api/runs/${id}`).catch(() => null),
    ]);
    const meta = document.getElementById("runmeta");
    const box = document.getElementById("runlog");
    if (!box) return;
    if (meta && detail?.item) {
      const item = { ...detail.item, status: data.status || detail.item.status };
      const cost = runDuration(item);
      meta.textContent = [
        `状态 ${({ success: "成功", failed: "失败", running: "运行中", queued: "排队", stopped: "已停止" }[item.status] || item.status || "—")}`,
        item.started_at ? `开始 ${item.started_at}` : "",
        cost ? `时长 ${cost}` : "",
      ].filter(Boolean).join(" · ");
    }
    box.textContent = data.text || "等待输出…";
    box.scrollTop = box.scrollHeight;
    if (data.status === "running" || data.status === "queued") setTimeout(tick, 1000);
  };
  tick();
}
function userDialog(user) {
  const pages = state.cache.pages || [];
  modal(`<h3>${user ? "编辑用户" : "新建用户"}</h3>
    <label class="field"><span>用户名</span><input id="username" value="${esc(user?.username || "")}"></label>
    <label class="field"><span>密码${user ? "，留空不修改" : ""}</span><input id="password" type="password"></label>
    <label class="field"><span>角色</span><select id="role"><option value="user" ${user?.role !== "admin" ? "selected" : ""}>普通用户</option><option value="admin" ${user?.role === "admin" ? "selected" : ""}>管理员</option></select></label>
    <div class="field"><span>页面权限</span>${pages.map((page) => `<label class="row"><input type="checkbox" value="${page.id}" ${(user ? user.permissions : ["dashboard", "tasks", "projects", "logs", "assistant"]).includes(page.id) ? "checked" : ""}> ${esc(page.label)}</label>`).join("")}</div>
    <div class="actions"><button class="btn ghost" id="cancel">取消</button><button class="btn primary" id="save">保存</button></div>`);
  document.getElementById("cancel").onclick = closeModal;
  document.getElementById("save").onclick = async () => {
    const permissions = [...document.querySelectorAll('#modal input[type="checkbox"]:checked')].map((item) => item.value);
    const body = { username: val("username"), password: val("password"), role: val("role"), permissions };
    try {
      await api(user ? `/api/users/${user.id}` : "/api/users", { method: user ? "PUT" : "POST", body });
      closeModal(); go("users");
    } catch (error) { toast(error.message, false); }
  };
}

async function boot() {
  document.documentElement.classList.toggle("dark", localStorage.getItem("st-theme") === "dark");
  try {
    const data = await api("/api/me");
    state.me = data.user;
    state.pages = data.pages;
    if (data.user && localStorage.getItem("st-theme") === null) {
      const settings = await api("/api/settings").catch(() => null);
      if (settings?.theme === "dark") document.documentElement.classList.add("dark");
    }
    shell();
    const remembered = pageFromHash();
    const start = remembered && state.me.permissions.includes(remembered)
      ? remembered
      : (state.me.permissions.includes("dashboard") ? "dashboard" : state.me.permissions[0]);
    await go(start);
  } catch {
    showLogin();
  }
}
window.addEventListener("hashchange", () => {
  const page = pageFromHash();
  if (!state.me || !page || page === state.page) return;
  if (!state.me.permissions.includes(page)) return;
  go(page);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (modalDismiss) modalDismiss();
  else closeModal();
});
boot();
