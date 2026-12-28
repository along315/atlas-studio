import { useEffect, useRef, useState, type FormEvent, type MouseEvent, type ChangeEvent } from "react";
import { Activity, ArrowRight, BookOpen, Check, ChevronLeft, ChevronRight, CircleAlert, Feather, FilePlus2, Images, Layers, Library, PenLine, RefreshCw, Search, SlidersHorizontal, Sparkles, X, type LucideIcon } from "lucide-react";
import { api, type User } from "./api";
import StudioShell from "./StudioShell";
import StudioPaper, { Status, type Article, type StudioEvent, type Operation, engineName, formatTime, singleModel } from "./StudioPaper";
import "./atlas.css";
import "./product.css";

type Page = "创作台" | "稿件库" | "服务状态";
type Health = {
  stream_mode: "live" | "snapshot"; production: boolean; image_origin: "provider" | "local";
  models?: { simple: string; complex: string; image: string };
  ready: boolean; model: string; image: string; checkpoint: string; parallelism: number; circuits: Record<string, string> };
type LibraryPage = { items: Article[]; total: number };
type Write = (action: Operation, payload: Record<string, unknown>, wait?: boolean) => Promise<void>;
const pageSize = 12;
const channelNames: Record<string, string> = { model: "文字模型", image: "配图引擎" };
const circuitNames: Record<string, string> = { closed: "正常", open: "已熔断", half_open: "半开探测" };
const pages: [Page, LucideIcon][] = [["创作台", Feather], ["稿件库", Library], ["服务状态", Activity]];
type Settings = {
  product_id: string; product_name: string; product_details: string; image_brief: string;
  purpose: string; tone: string; count: string; complexity: string;
};
const blankSettings: Settings = {
  product_id: "", product_name: "", product_details: "", image_brief: "",
  purpose: "guide", tone: "实用", count: "3", complexity: "auto",
};

/** 根据 health（可选服务状态对象）返回顶栏模式短名，探针未返回时为空字符串，无异常。 */
function deployment(health?: Health): string {
  if (!health) return "";
  if (!health.ready) return "服务未就绪";
  if (health.image_origin === "provider") return "外部配图";
  if (health.model === "offline") return "离线模式";
  return engineName(health.model, "text");
}

/** 转换接口错误。参数 error 为未知错误，返回可展示的字符串，无异常。 */
function explain(error: unknown) {
  return error instanceof Error ? error.message : "暂时无法读取数据，请重试。";
}

/** 为一次创作请求分配标识。无参数，返回字符串，无异常。 */
function requestId() {
  return Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-");
}

/**
 * 呈现独立创作台，按权限管理稿件选择、版本操作和事件订阅。
 * @param props 包含当前登录用户 user 的对象，类型为 User。
 * @returns 工作室 React 元素。
 * @throws 无，失败提示保留在当前操作区。
 */
export default function Product({ user }: { user: User }) {
  const writable = ["admin", "operator"].includes(user.role);
  const allowed = writable || user.role === "reviewer";
  const [page, setPage] = useState<Page>(writable ? "创作台" : "稿件库");
  const [health, setHealth] = useState<Health>();
  const [healthError, setHealthError] = useState("");
  const [loading, setLoading] = useState(false);
  const [library, setLibrary] = useState<LibraryPage>();
  const [listError, setListError] = useState("");
  const [offset, setOffset] = useState(0);
  const [article, setArticle] = useState<Article>();
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [cycle, setCycle] = useState(0);
  const [streamInfo, setStreamInfo] = useState("");
  const [delta, setDelta] = useState("");
  const [liveNode, setLiveNode] = useState("");
  const [settings, setSettings] = useState(blankSettings);
  const [brief, setBrief] = useState("");
  const selected = useRef(false);
  const listSerial = useRef(0);
  const healthSerial = useRef(0);
  const writing = useRef(false);
  const retry = useRef({ body: "", id: "" });
  const running = article?.status === "queued" || article?.status === "running";
  const offline = health?.production === false && health.model === "offline" && health.image === "offline";

  /** 拉取健康探针。无参数，返回 Promise<void>，失败保存为可重试状态。 */
  async function loadHealth() {
    const serial = ++healthSerial.current;
    setHealthError("");
    try {
      const data = await api<Health>("/api/studio/health");
      if (serial === healthSerial.current) setHealth(data);
    } catch (reason) {
      if (serial === healthSerial.current) {
        setHealth(undefined);
        setHealthError(explain(reason));
      }
    }
  }

  /** 分页拉取并仅在首次打开时展示最新稿件。参数 start 为数字偏移，返回 Promise<void>，无外抛异常。 */
  async function loadList(start: number) {
    const serial = ++listSerial.current;
    setLoading(true);
    setListError("");
    try {
      const data = await api<LibraryPage>(`/api/articles?limit=${pageSize}&offset=${start}`);
      if (serial !== listSerial.current) return;
      setLibrary(data);
      setOffset(start);
      if (!selected.current && data.items.length) {
        selected.current = true;
        setArticle(data.items[0]);
      }
    } catch (reason) {
      if (serial === listSerial.current) setListError(explain(reason));
    } finally {
      if (serial === listSerial.current) setLoading(false);
    }
  }

  /** 登录有效且可读时才查询。无参数和返回值，无异常。 */
  function initialize() {
    if (allowed) {
      void loadHealth();
      void loadList(0);
    }
  }
  useEffect(initialize, [allowed]);

  /** 从已落库文章订阅事件。无参数，返回清理函数或空值，无异常。 */
  function subscribe() {
    setDelta("");
    setLiveNode("");
    setStreamInfo("");
    if (!article || !running || busy) return;
    const live = article.stream_mode === "live";
    const path = "/api/articles/" + article.id;
    const version = article.version;
    let closed = false;
    let cursor = 0;
    let text = "";
    let source: EventSource | undefined;
    let timer = 0;
    let polling = false;
    let reconnect = 0;

    /** 释放连接与补偿轮询。无参数、返回值或异常。 */
    function stop() {
      closed = true;
      source?.close();
      window.clearTimeout(timer);
      window.clearTimeout(reconnect);
    }

    /** 以持久化详情判定终态，防止恢复同一版时旧失败事件截断新任务。无参数，返回 Promise<void>，无外抛异常。 */
    async function reconcile() {
      if (closed || polling) return;
      polling = true;
      try {
        const saved = await api<Article>(path);
        if (closed || writing.current) return;
        if (saved.version !== version || ["completed", "failed"].includes(saved.status)) {
          stop();
          setArticle(saved);
          void loadList(0);
          return;
        }
        setArticle(saved);
      } catch (reason) {
        if (!closed) setStreamInfo(explain(reason) + " 正在重新连接…");
      } finally {
        polling = false;
        if (!closed) {
          window.clearTimeout(timer);
          timer = window.setTimeout(reconcile, 3500);
        }
      }
    }

    /** 处理同一稿件的增量。参数 event 为 SSE 消息事件，无返回值，解析错误切换到读回。 */
    function receive(event: MessageEvent<string>) {
      if (closed || writing.current) return;
      try {
        const record = JSON.parse(event.data) as StudioEvent;
        if (!Number.isSafeInteger(record.seq) || record.seq <= cursor || record.version !== version) return;
        cursor = record.seq;
        setLiveNode(record.node);
        if (record.type === "text") {
          // 仅把供应商的真实增量放进临时正文。离线成稿的投影直接回读持久化结果。
          if (live && record.source === "live") {
            text += record.message;
            setDelta(text);
            setStreamInfo("正在接收模型正文…");
          } else if (record.source === "snapshot") {
            void reconcile();
          }
        } else if (record.type === "reset") {
          text = "";
          setDelta("");
          setStreamInfo(record.message);
        } else if (record.type === "done" || record.type === "failed") {
          text = "";
          setDelta("");
          // 终态带有已落库稿件，先停止接收旧流。缺快照时保留补偿查询直到拿到有效详情。
          const final = record.article;
          if (final && path === "/api/articles/" + final.id && final.version === version &&
            (final.status === "completed" || final.status === "failed")) {
            stop();
            setArticle(final);
            void loadList(0);
          } else void reconcile();
        } else {
          setStreamInfo(record.message);
        }
      } catch {
        interrupted();
      }
    }

    /** 断线时补读详情；浏览器利用 Last-Event-ID 自动续接。无参数、返回值或异常。 */
    function interrupted() {
      if (!closed) {
        setStreamInfo("事件流中断，正在核对最新稿件…");
        void reconcile();
        // 网络层拒绝建立连接时浏览器可能不会自动重连，显式从最后成功解析的序号继续。
        if (!source || source.readyState === EventSource.CLOSED) {
          window.clearTimeout(reconnect);
          reconnect = window.setTimeout(connect, 4000);
        }
      }
    }

    /** 建立同源事件流。无参数，返回空值，连接异常转为重新核对。 */
    function connect() {
      if (closed) return;
      try {
        source = new EventSource(path + "/events?after=" + cursor);
        source.onmessage = receive;
        source.onerror = interrupted;
      } catch {
        interrupted();
      }
    }

    timer = window.setTimeout(reconcile, 3500);
    connect();
    return stop;
  }
  useEffect(subscribe, [article?.id, article?.version, running, cycle, busy]);

  /** 清除上一个操作的反馈。无参数、返回值或异常。 */
  function clearNotice() {
    setError("");
    setMessage("");
  }

  /** 访问一级菜单。参数 next 为 Page 页名，返回空，无异常。 */
  function visit(next: Page) {
    if (writing.current) return;
    clearNotice();
    setPage(next);
    if (!allowed) return;
    if (next === "创作台" && article) void openArticle(article.id);
    if (next === "稿件库") void loadList(offset);
    if (next === "服务状态") void loadHealth();
  }

  /** 读取原稿并按需切换编辑上下文。参数 id 为字符串主键，返回 Promise<void>，错误就地显示。 */
  async function openArticle(id: string) {
    if (writing.current) return;
    writing.current = true;
    selected.current = true;
    setBusy("读取中");
    setError("");
    setMessage("");
    try {
      const saved = await api<Article>("/api/articles/" + id);
      setArticle(saved);
      setCycle(cycle + 1);
      setPage("创作台");
      window.scrollTo(0, 0);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      writing.current = false;
      setBusy("");
    }
  }

  /** 刷新当前详情或列表。无参数、返回值或异常。 */
  function refresh() {
    if (article) void openArticle(article.id);
    else void loadList(0);
  }

  /** 初始化新稿。无参数、返回值或异常，正式商品资料只在主动沿用时复制。 */
  function newDraft() {
    // 只有完全离线的样本工作区可带入当前演示商品，正式新稿不能隐式沿用上一份商品资料。
    if (offline && article?.demo && !brief.trim()) {
      setSettings({ ...blankSettings, product_id: article.product_id, product_name: article.product_name || "" });
    } else if (!brief.trim()) setSettings(blankSettings);
    selected.current = true;
    setArticle(undefined);
    setMessage("");
    setError("");
    setPage("创作台");
    window.scrollTo(0, 0);
    requestAnimationFrame(focusBrief);
  }

  /** 等待跨页表单挂载才定位输入区。无参数、返回值或异常。 */
  function focusBrief() { document.getElementById("studio-brief")?.focus(); }

  /** 单列布局优先展示新稿，改写后返回新版本的开头。无参数、返回值或异常。 */
  function revealResult() {
    const stage = document.getElementById("studio-stage");
    if (stage && (stage.getBoundingClientRect().top < 60 || stage.getBoundingClientRect().top > window.innerHeight * .55)) {
      stage.scrollIntoView({ block: "start" });
    }
  }

  /**
   * 提交带版本保护的动作，并回读详情与库列表。
   * @param action Operation 动作名，空字符串表示新建。
   * @param payload 记录类型的输入参数，不含用户与店铺。
   * @param wait 可选布尔值，指定同步等待。
   * @returns Promise<void>，失败时保留当前输入和服务器快照。
   * @throws 无，错误转为用户可读信息。
   */
  async function write(action: Operation, payload: Record<string, unknown>, wait = false) {
    if (writing.current || !writable || (action && !article)) return;
    writing.current = true;
    selected.current = true;
    setBusy(action === "adopt" ? "送审中" : wait ? "等待生成" : "提交中");
    setMessage("");
    setError("");
    const base = "/api/articles";
    const suffix = action === "settle" ? "calls/" + encodeURIComponent(String(payload.call)) + "/settle" : action;
    const target = action && article ? base + "/" + article.id + "/" + suffix : base;
    const data = { ...payload };
    // 旧版本的调用也可能需要补充回执，核账必须使用调用自身的版本。
    if (action === "settle") delete data.call;
    else if (action) data.version = article?.version;
    else {
      // 只在结果未知且输入一致时复用请求号，成功后允许相同简报再次创作。
      const body = JSON.stringify(payload);
      if (retry.current.body !== body) retry.current = { body, id: requestId() };
      data.request_id = retry.current.id;
    }
    let saved: Article | undefined;
    try {
      saved = await api<Article>(target + (wait ? "?wait=true" : ""), {
        method: "POST", body: JSON.stringify(data),
      });
      retry.current = { body: "", id: "" };
      setArticle(saved);
      setPage("创作台");
      setCycle(cycle + 1);
      if (!action || action === "rewrite" || action === "resume" || action === "rollback") requestAnimationFrame(revealResult);
      if (action === "adopt") setMessage("已送至素材库待审，可在配图下查看素材编号。");
      if (action === "settle") setMessage("已登记核账凭证。");
      if (!action) setBrief("");
      const latest = await api<Article>(base + "/" + saved.id);
      setArticle(latest);
    } catch (reason) {
      setError((saved ? "提交已成功，回读失败。请刷新稿件。 " : "") + explain(reason));
      // 送审可能只有部分图片成功，冲突时也应读取最新版本而非覆盖对方修改。
      if (!saved && action && article) {
        try {
          setArticle(await api<Article>(base + "/" + article.id));
        } catch {
          setError(explain(reason) + " 暂时无法核对稿件，请刷新。");
        }
      }
    } finally {
      void loadList(0);
      writing.current = false;
      setBusy("");
    }
  }

  /** 将原稿简报放回编辑区。无参数、返回值或异常。 */
  function reuse() {
    if (!article || (article.demo && health?.production !== false)) return;
    setBrief(article.brief);
    setSettings({
      product_id: article.product_id, product_name: article.product_name || "", product_details: article.product_details || "",
      image_brief: article.image_brief || "", purpose: article.purpose || "guide", tone: article.tone,
      count: String(article.image_count), complexity: article.complexity,
    });
    document.getElementById("studio-brief")?.focus();
  }

  return <StudioShell<Page> user={user} current={page} pages={allowed ? pages : []}
    mode={deployment(health)} onVisit={visit}>
    {!allowed ? <p className="notice warning">当前身份无权查看工作室，请使用内容运营或审核账号登录。</p> : <>
      <div className="page-head">
        <div><h1>{page}</h1><p>{page === "创作台" ? writable ? "从一份简报开始，预览文稿并挑选配图。" : "只读预览本店文稿、配图与生成记录。"
          : page === "稿件库" ? "按创建时间查看本店稿件，回到任一版本的创作记录。" : "检查当前的创作引擎、任务恢复与服务保护状态。"}</p></div>
        <div className="actions">
          {page === "创作台" && <button onClick={refresh} disabled={!!busy}><RefreshCw />刷新稿件</button>}
          {page !== "服务状态" && writable && <button onClick={newDraft} disabled={!!busy || loading}><FilePlus2 />新建稿件</button>}
          {page === "服务状态" && <button onClick={loadHealth}><RefreshCw />重新检测</button>}
        </div>
      </div>
      {(busy || error || message) && <div className={"studio-feedback notice " + (busy ? "info" : error ? "danger" : "success")}
        role={error ? "alert" : "status"}>
        {busy ? busy + "…" : error ? <><CircleAlert size={16} /> {error}</> : message}
        {!busy && <button aria-label="关闭提示" className="icon-btn" onClick={clearNotice}><X /></button>}
      </div>}
      {listError && page !== "服务状态" && <div className="notice warning" role="alert">稿件库读取失败 · {listError}</div>}
      {page === "创作台" && <div className={writable ? "studio-layout" : "studio-review"}>
        {writable && <BriefForm {...{ brief, setBrief, offline, busy, write, reuse, health, settings, setSettings }} hasArticle={!!article && (!article.demo || health?.production === false)} />}
        {article ? <StudioPaper key={article.id + ":" + article.version} production={health?.production} admin={user.role === "admin"} {...{ article, busy, writable, write, refresh }}
          liveNode={running ? liveNode : ""} delta={running ? delta : ""} streamInfo={running ? streamInfo : ""} />
          : loading ? <div className="loading">正在读取稿件…</div> : <BlankPaper brief={brief} />}
      </div>}
      {page === "稿件库" && <Archive {...{ library, offset, loading, loadList, openArticle, busy }} />}
      {page === "服务状态" && <Probe health={health} error={healthError} />}
    </>}
  </StudioShell>;
}

type BriefProps = {
  brief: string; setBrief: (text: string) => void; offline: boolean; busy: string; write: Write;
  settings: Settings; setSettings: (value: Settings) => void;
  reuse: () => void; hasArticle: boolean; health?: Health;
};

/** 配置创作条件。参数 props 为 BriefProps 简报与提交操作，返回表单元素，无外抛异常。 */
function BriefForm({ brief, setBrief, offline, busy, write, reuse, hasArticle, health, settings, setSettings }: BriefProps) {
  const name = settings.product_name.trim() || "这款商品";
  const hasImages = Number(settings.count) > 0;
  const disallowed = health?.production && (health.model === "offline" || (hasImages && health.image_origin !== "provider"));
  const canSubmit = health?.ready && health.production !== undefined && !disallowed &&
    settings.product_id.trim() && (!health.production || settings.product_name.trim()) && brief.trim().length >= 2;
  /** 更新商品参数。参数 event 为输入、选择或多行文本事件，返回空，无异常。 */
  function configure(event: ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) {
    const { name: key, value } = event.currentTarget;
    setSettings({ ...settings, [key]: value });
  }
  /** 仅显式选择离线示例时填入演练商品。无参数、返回值或异常。 */
  function example() {
    setSettings({ ...blankSettings, product_id: "TRAVEL-01", product_name: "远行服务包" });
    setBrief("为第一次出行的客户写一篇远行服务包使用指南");
  }
  /** 读取编辑区。参数 event 为文本框修改事件，返回空，无异常。 */
  function edit(event: ChangeEvent<HTMLTextAreaElement>) {
    setBrief(event.target.value);
  }
  /** 将选定示例作为可编辑输入。参数 event 为按钮事件，返回空，无异常。 */
  function suggest(event: MouseEvent<HTMLButtonElement>) {
    setBrief(event.currentTarget.value);
  }
  /** 从原生表单组装参数。参数 event 为表单提交事件，无返回值，异常由写入函数处理。 */
  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    const form = new FormData(event.currentTarget);
    void write("", {
      brief: brief.trim(), product_id: settings.product_id.trim(), tone: settings.tone,
      product_name: settings.product_name.trim() || undefined, product_details: settings.product_details.trim(),
      purpose: settings.purpose, image_brief: hasImages ? settings.image_brief.trim() : "",
      image_count: Number(settings.count), complexity: singleModel(health?.model) ? "auto" : settings.complexity,
      simulate_failure: offline && hasImages && form.has("failure"),
    }, form.has("wait"));
  }
  return <form className="panel studio-settings" onSubmit={create}>
    <div className="panel-head"><h2><SlidersHorizontal />创作设置</h2>
      {hasArticle && <button type="button" className="link" disabled={!!busy} onClick={reuse}>沿用简报</button>}</div>
    <fieldset disabled={!!busy} className="studio-fields">
      <div className="studio-pair">
        <label className="field">商品编号<input name="product_id" maxLength={64} required pattern="[A-Za-z0-9_\-]{1,64}" title="仅限英文字母、数字、下划线和连字符" placeholder="输入商品编号" value={settings.product_id} onChange={configure} /></label>
        <label className="field">商品名称<input name="product_name" maxLength={100} required={health?.production} placeholder={health?.production ? "输入商品名称" : "选填"} value={settings.product_name} onChange={configure} /></label>
      </div>
      <label className="field">内容用途<select name="purpose" value={settings.purpose} onChange={configure}>
        <option value="guide">使用指南</option><option value="detail">商品详情</option><option value="promo">推广文案</option>
      </select></label>
      <details className="studio-material"><summary><BookOpen size={15} /> 商品资料与配图要求</summary>
        <label className="field">商品资料<textarea name="product_details" value={settings.product_details} onChange={configure} maxLength={1500} placeholder="填写经过核实的功能、规格与使用条件" /></label>
        {hasImages && <label className="field">配图要求<textarea name="image_brief" maxLength={500} value={settings.image_brief} onChange={configure} placeholder="主体、构图与使用场景" /></label>}
      </details>
      <div className="field">
        <label htmlFor="studio-brief" className="between">创作简报<small>{brief.length} / 800</small></label>
        <textarea id="studio-brief" rows={5} minLength={2} maxLength={800} required value={brief}
          placeholder="写下目标读者、主题与想传达的重点…" onChange={edit} />
        <div className="row studio-prompts">
          <button type="button" value={"为第一次使用的客户写一篇" + name + "的操作指南"} onClick={suggest}>新手指南</button>
          <button type="button" value={"介绍" + name + "的准备流程，按时间顺序列清单"} onClick={suggest}>准备清单</button>
          <button type="button" value={"整理新客户最关心的" + name + "常见问题"} onClick={suggest}>常见问答</button>
        </div>
      </div>
      <fieldset className="studio-tones"><legend>写作语气</legend>
        <label><input type="radio" name="tone" value="实用" checked={settings.tone === "实用"} onChange={configure} />实用</label>
        <label><input type="radio" name="tone" value="温暖" checked={settings.tone === "温暖"} onChange={configure} />温暖</label>
        <label><input type="radio" name="tone" value="专业" checked={settings.tone === "专业"} onChange={configure} />专业</label>
        <label><input type="radio" name="tone" value="轻松" checked={settings.tone === "轻松"} onChange={configure} />轻松</label>
      </fieldset>
      <div className="studio-pair">
        <label className="field">配图数量<select name="count" value={settings.count} onChange={configure}>
          <option value="0">纯文字</option>
          <option value="1">1 张</option><option value="2">2 张</option><option value="3">3 张</option>
          <option value="4">4 张</option><option value="5">5 张</option><option value="6">6 张</option>
        </select></label>
        <label className="field">模型路由{singleModel(health?.model) ? <input readOnly value="按部署模型" /> : <select name="complexity" value={settings.complexity} onChange={configure}>
          <option value="auto">自动判断</option><option value="simple">简单任务</option><option value="complex">复杂任务</option>
        </select>}</label>
      </div>
      <details><summary>生成选项</summary>
        <label className="check"><input type="checkbox" name="wait" />等待完整结果（非流式）</label>
        {offline && <button type="button" className="link" onClick={example}>填入演示商品</button>}
        {offline && hasImages && <label className="check"><input type="checkbox" name="failure" />模拟配图失败</label>}
      </details>
      <div className="studio-submit">
        {!health?.ready && <p className="notice warning" role="status">创作引擎尚未就绪，请在服务状态中重新检测。</p>}
        {disallowed && <p className="notice warning">生产稿件需配置文字模型和所选配图服务。无需配图时可选择纯文字。</p>}
        <button className="primary wide" disabled={!canSubmit}><Sparkles />开始创作</button>
        {health && <small>文字 {engineName(health.model, "text")} · {health.stream_mode === "live" ? "实时增量" : "成稿展示"} · {hasImages ? engineName(health.image, "image") : "纯文字"} · 检查点 {health.checkpoint}</small>}
      </div>
    </fieldset>
  </form>;
}

/** 以原创装饰插图呈现待提交简报。参数 brief 为字符串输入，返回预览元素，无异常。 */
function BlankPaper({ brief }: { brief: string }) {
  return <section className="panel paper studio-blank">
    <div className="panel-head"><h2><PenLine />稿件预览</h2><span className="badge neutral">尚未生成</span></div>
    <div className="studio-sheet">
      <svg viewBox="0 0 340 202" width="340" aria-hidden="true">
        <ellipse cx="171" cy="172" rx="135" ry="13" fill="#dceae8" />
        <g transform="rotate(-10 147 104)"><rect x="67" y="27" width="152" height="134" rx="8" fill="#cae5df" stroke="#98c6be" />
          <path d="M83 53H151M83 65H123" stroke="#71aa9e" strokeWidth="5" strokeLinecap="round" /></g>
        <rect x="107" y="17" width="148" height="156" rx="9" fill="white" stroke="#9cbab9" />
        <rect x="120" y="30" width="122" height="68" rx="5" fill="#d3e9ea" />
        <circle cx="214" cy="50" r="12" fill="#f7bd66" />
        <path d="m120 80 31-26 50 44h-81Z" fill="#639f9c" /><path d="m148 98 44-34 50 24v10Z" fill="#257b76" />
        <path d="M123 115H211M123 130H235M123 144H187" stroke="#c5d6de" strokeWidth="5" strokeLinecap="round" />
        <path d="M210 146l10-24 55-53q6-5 12 1t0 12l-55 54Z" fill="#eab76c" stroke="#ae8246" />
        <path d="m210 146 10-24 12 14Z" fill="#fae5bf" /><path d="m210 146 4-10 6 6Z" fill="#1a4852" />
        <path d="M66 95v22M55 106h22M270 29v14M263 36h14" stroke="#37998f" strokeWidth="3" strokeLinecap="round" />
      </svg>
      <h3>{brief.trim() || "今天想写点什么？"}</h3>
      <p className="muted">{brief.trim() ? "简报就绪后，点击「开始创作」。" : "填写简报，或从左侧选择一个主题。"}</p>
      <div className="row"><Feather size={16} />选题<ArrowRight size={14} /><PenLine size={16} />写作<ArrowRight size={14} /><Images size={16} />配图</div>
    </div>
  </section>;
}

type ArchiveProps = {
  library?: LibraryPage; offset: number; busy: string; loading: boolean;
  loadList: (start: number) => Promise<void>; openArticle: (id: string) => Promise<void>;
};

/** 展示分页稿件与当前页筛选。参数 props 为 ArchiveProps，返回稿件库元素，无外抛异常。 */
function Archive({ library, offset, busy, loading, loadList, openArticle }: ArchiveProps) {
  const [term, setTerm] = useState("");
  const [state, setState] = useState("");
  /** 筛选本页。参数 event 为输入或选择事件，返回空，无异常。 */
  function filter(event: ChangeEvent<HTMLInputElement | HTMLSelectElement>) {
    if (event.target.name === "term") setTerm(event.target.value);
    else setState(event.target.value);
  }
  /** 打开选稿。参数 event 为按钮点击事件，返回空，无异常。 */
  function open(event: MouseEvent<HTMLButtonElement>) {
    void openArticle(event.currentTarget.value);
  }
  /** 按偏移翻页。参数 event 为按钮点击事件，返回空，无异常。 */
  function turn(event: MouseEvent<HTMLButtonElement>) {
    void loadList(Number(event.currentTarget.value));
  }
  const cards = [];
  for (const item of library?.items ?? []) {
    if (state && item.status !== state) continue;
    if (!([item.title, item.brief, item.request_id, item.product_id, item.product_name].join(" ")).toLowerCase().includes(term.trim().toLowerCase())) continue;
    cards.push(<button key={item.id} className="studio-card" value={item.id} onClick={open} disabled={!!busy}>
      <div className="studio-thumb">{item.images[0] ? <img loading="lazy" src={item.images[0].url} alt={item.images[0].caption} /> : <Feather />}</div>
      <div className="studio-caption">
        <div className="between"><Status status={item.status} /><small>V{item.version} · {item.images.length} 张图</small></div>
        <strong>{item.title || item.brief}</strong>
        <small>{item.product_id} · {formatTime(item.created_at)} · {item.tone}</small>
      </div>
    </button>);
  }
  return <section className="panel">
    <div className="panel-head"><h2>全部稿件 {library && "· " + library.total}</h2>
      <div className="actions">
        <div className="search"><Search /><input name="term" aria-label="搜索本页稿件" value={term} onChange={filter} placeholder="本页商品、标题、简报、请求号" /></div>
        <select aria-label="本页稿件状态" value={state} onChange={filter}><option value="">本页全部状态</option>
          <option value="completed">已完成</option><option value="running">生成中</option><option value="queued">排队中</option><option value="failed">已失败</option></select>
        <button onClick={turn} value={offset} disabled={loading}><RefreshCw />刷新</button>
      </div>
    </div>
    {loading ? <div className="loading">正在读取稿件…</div> : cards.length ? <div className="studio-cards">{cards}</div>
      : library && <div className="empty">{library.total ? "本页没有匹配的稿件。" : "本店尚无稿件。"}</div>}
    {library && library.total > pageSize && <div className="pagination">
      <button onClick={turn} value={offset - pageSize} disabled={loading || !offset}><ChevronLeft />上一页</button>
      {1 + offset / pageSize} / {Math.ceil(library.total / pageSize)}
      <button onClick={turn} value={offset + pageSize} disabled={loading || offset + pageSize >= library.total}>下一页<ChevronRight /></button>
    </div>}
  </section>;
}

/** 展示服务可用性。参数 health 为可选 Health 探针，error 为错误字符串，返回状态面板，无异常。 */
function Probe({ health, error }: { health?: Health; error: string }) {
  if (error) return <p className="notice danger" role="alert">{error}</p>;
  if (!health) return <div className="loading">正在检测服务…</div>;
  const circuits = [];
  for (const [key, state] of Object.entries(health.circuits)) circuits.push(<div className="list-item between" key={key}><strong>{channelNames[key] ?? key}</strong><code>{circuitNames[state] ?? state}</code></div>);
  return <div className="grid-2">
    <section className="panel"><div className="panel-head"><h2><Layers />引擎配置</h2>
      <span className={health.ready ? "badge success" : "badge warning"}>{health.ready ? <Check /> : <CircleAlert />}{health.ready ? "就绪" : "未就绪"}</span></div>
      <dl className="kv"><dt>文字模型</dt><dd>{engineName(health.model, "text")}</dd><dt>配图引擎</dt><dd>{engineName(health.image, "image")}</dd>
        <dt>运行环境</dt><dd>{health.production ? "生产" : "非生产"}</dd>
        <dt>正文输出</dt><dd>{health.stream_mode === "live" ? "模型实时增量" : "成稿展示"}</dd>
        <dt>图片来源</dt><dd>{health.image_origin === "provider" ? "外部服务" : health.image_origin === "local" ? "本地绘制" : "未报告"}</dd>
        {health.models && <><dt>简单任务</dt><dd>{health.models.simple}</dd><dt>复杂任务</dt><dd>{health.models.complex}</dd><dt>生图模型</dt><dd>{health.models.image || "未配置"}</dd></>}
        <dt>检查点</dt><dd>{health.checkpoint}</dd><dt>配图并发上限</dt><dd>{health.parallelism}</dd></dl>
    </section>
    <section className="panel"><div className="panel-head"><h2><Activity />熔断状态</h2></div>
      {circuits.length ? <div className="list">{circuits}</div> : <p className="muted">当前没有熔断记录。</p>}
    </section>
  </div>;
}
