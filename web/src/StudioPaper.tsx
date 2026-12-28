import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react";
import { Check, CircleAlert, Clipboard, FileClock, Image as Picture, LoaderCircle, Maximize2, PenLine, RotateCcw, Send, WandSparkles, X } from "lucide-react";
import { api } from "./api";

export type Operation = "" | "resume" | "rewrite" | "adopt" | "settle";
type Version = { version: number; title: string; body: string; topic: string; created_at: string; instruction?: string };
type Art = { id: string; position: number; caption: string; url: string; asset_id: string | null };
type Metric = {
  request_id: string; version: number; node: string; position: number; model: string; mode: string;
  attempt: number; status: string; input_tokens: number; output_tokens: number; elapsed_ms: number;
  cost_cents: number | null; billing: string; pricing_version: string; error: string; provider_id: string; usage_known: boolean;
};
export type Article = Version & {
  id: string; request_id: string; brief: string; product_id: string; tone: string; image_count: number;
  complexity: string; status: "queued" | "running" | "failed" | "completed"; node: string; error: string;
  updated_at: string; images: Art[]; metrics: Metric[]; cost_cents: number; currency: string;
  pending_costs: number; model_mode: string; image_mode: string;
};
export type StudioEvent = { seq: number; type: string; node: string; message: string; version: number; created_at: string };
type History = { events: StudioEvent[]; versions: Version[] };
type PaperProps = {
  article: Article; busy: string; liveNode: string; delta: string; streamInfo: string; writable: boolean; admin: boolean;
  write: (action: Operation, data: Record<string, unknown>, wait?: boolean) => Promise<void>; refresh: () => void;
};
const states = { queued: "排队中", running: "生成中", failed: "已失败", completed: "已完成" };
const colors = { queued: "neutral", running: "info", failed: "danger", completed: "success" };
const nodes: Record<string, string> = { topic: "选题", writing: "写作", images: "配图", workflow: "编排" };
const bills: Record<string, string> = { offline: "离线", estimated: "估算", pending: "待核账", confirmed: "已确认", free: "免费" };
const callStates: Record<string, string> = { running: "执行中", success: "成功", failed: "失败", interrupted: "已中断" };
const complexities: Record<string, string> = { auto: "自动判断", simple: "简单任务", complex: "复杂任务" };
const engines: Record<string, string> = { gateway: "模型网关", openai: "兼容接口", cli: "本地 CLI", appkey: "AppKey 接口", invalid: "配置无效" };

/** 根据来源 source（字符串）和通道 channel（文字或图片）返回引擎中文名，未知来源保留原值，无异常。 */
export function engineName(source: string, channel: "text" | "image"): string {
  // 同一个离线标识在两种通道中分别表示模板写作与本地绘图，不能把插画归到文字模型名下。
  if (source === "offline") return channel === "image" ? "本地插画" : "离线模板";
  return engines[source] ?? source;
}

/** 判断 mode（可选文字模式字符串）是否只使用一个部署模型，返回布尔值，无异常。 */
export function singleModel(mode?: string): boolean {
  return mode === "cli" || mode === "appkey";
}

/** 转换本地日期。参数 iso 为时间字符串，返回日期字符串，无异常。 */
export function formatTime(iso: string) {
  return new Date(iso).toLocaleString("zh-CN", { hour12: false });
}

/** 解析节点名。参数 key 为英文标识字符串，返回中文名或原值，无异常。 */
export function nodeName(key: string) {
  return nodes[key] ?? key;
}

/** 显示稿件状态。参数 status 为 Article 状态，返回徽标元素，无异常。 */
export function Status({ status }: { status: Article["status"] }) {
  return <span className={"badge " + colors[status]}>{states[status]}</span>;
}

/** 按真实节点显示执行进度。参数 article 为 Article，liveNode 为实时节点字符串，返回进度列表，无异常。 */
function Steps({ article, liveNode }: Pick<PaperProps, "article" | "liveNode">) {
  const keys = ["topic", "writing", "images"];
  const current = keys.indexOf(liveNode || article.node);
  const list = [];
  for (const [i, key] of keys.entries()) {
    const done = article.status === "completed" || i < current;
    const active = !done && current === i;
    const failed = active && article.status === "failed";
    list.push(<li key={key} className={done ? "done" : failed ? "interrupted" : active ? "active" : ""} aria-current={active ? "step" : undefined}>
      <span>{done ? <Check size={14} /> : failed ? <CircleAlert size={14} /> : i + 1}</span>{nodeName(key)}
    </li>);
  }
  return <ol className="steps" aria-label="创作进度">{list}</ol>;
}

/** 呈现稿件、恢复入口与记录页签。参数 props 为 PaperProps 稿件和操作，返回预览元素，无外抛异常。 */
export default function StudioPaper(props: PaperProps) {
  const { article, busy, liveNode, delta, streamInfo, writable, write } = props;
  const [tab, setTab] = useState("稿件预览");
  const [copyInfo, setCopyInfo] = useState("");
  const [instruction, setInstruction] = useState("");
  const done = article.status === "completed";
  const failed = article.status === "failed";
  const active = !done && !failed;
  // 详情可能已包含完整正文，事件流仅用于补充尚未落库的增量，不能相加。
  const body = article.body || delta;
  const tabs = [];
  /** 改变显示页。参数 event 为按钮事件，返回空，无异常。 */
  function chooseTab(event: MouseEvent<HTMLButtonElement>) {
    setTab(event.currentTarget.value);
  }
  for (const name of ["稿件预览", "版本记录", "运行明细"]) {
    tabs.push(<button className={tab === name ? "active" : ""} aria-pressed={tab === name} key={name} value={name} onClick={chooseTab}>{name}</button>);
  }

  /** 复制当前标题和正文。无参数，返回 Promise<void>，不支持剪贴板时提示手动复制。 */
  async function copy() {
    try {
      await navigator.clipboard.writeText(article.title + "\n\n" + body);
      setCopyInfo("已复制");
    } catch {
      setCopyInfo("请选中正文手动复制");
    }
  }
  /** 从原检查点重试。无参数和返回值，错误由父组件处理。 */
  function resume() {
    void write("resume", {});
  }
  /** 记录改写要求。参数 event 为文本域事件，返回空，无异常。 */
  function edit(event: ChangeEvent<HTMLTextAreaElement>) {
    setInstruction(event.target.value);
  }
  /** 创建新版本。参数 event 为表单事件，返回空，错误由父组件处理。 */
  function rewrite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void write("rewrite", { instruction: instruction.trim() });
  }

  return <div className="stack">
    <section className="panel studio-stage" id="studio-stage">
      <div className="between"><Steps {...{ article, liveNode }} /><Status status={article.status} /></div>
      {active && <p className="studio-live" role="status"><LoaderCircle size={16} />{streamInfo || "正在等待节点返回…"}</p>}
      {failed && <div className="notice danger between" role="alert"><span>{article.error || "创作中断"}</span>
        {writable && <button disabled={!!busy} onClick={resume}><RotateCcw />恢复创作</button>}</div>}
    </section>
    <section className="paper studio-output">
      <div className="tabs">{tabs}</div>
      {tab === "稿件预览" ? <div className="stack">
        <div className="between">
          <span className="eyebrow">V{article.version}　/　{article.tone}　·　{body.length} 字符</span>
          {body && !active && <div className="actions"><small role="status">{copyInfo}</small><button className="small" onClick={copy}><Clipboard />复制文稿</button></div>}
        </div>
        <article className="prose studio-story">
          <h2>{article.title || article.topic || article.brief}</h2>
          <p className="muted">{article.product_id}　·　{formatTime(article.updated_at)}</p>
          {article.images[0] && <img className="cover" src={article.images[0].url} alt={article.images[0].caption} />}
          {body && <p className="studio-body">{body}</p>}
        </article>
        <details className="studio-original">
          <summary>简报与选题</summary>
          <dl className="kv"><dt>创作简报</dt><dd>{article.brief}</dd><dt>选题</dt><dd>{article.topic || "未生成"}</dd>
            {article.instruction && <><dt>改写要求</dt><dd>{article.instruction}</dd></>}
            <dt>模型路由</dt><dd>{singleModel(article.model_mode) ? "按部署模型" : complexities[article.complexity] ?? article.complexity}</dd>
            <dt>生成模式</dt><dd>文字 {engineName(article.model_mode, "text")} · 配图 {engineName(article.image_mode, "image")}</dd></dl>
        </details>
        {writable && (done || failed) && article.body && <details className="studio-original">
          <summary><PenLine size={16} /> 修改文稿</summary>
          <form className="stack" onSubmit={rewrite}>
            <label className="field">改写要求<textarea required minLength={2} maxLength={600} value={instruction} disabled={!!busy}
              onChange={edit} placeholder="例如，改成按出发时间排列的清单，语气更轻松。" /></label>
            <div className="between"><small>沿用选题，重新生成正文和配图。</small>
              <button className="primary" disabled={!!busy || instruction.trim().length < 2}><WandSparkles />生成新版本</button></div>
          </form>
        </details>}
      </div> : <Records {...props} metrics={tab === "运行明细"} />}
    </section>
    {tab === "稿件预览" && article.images.length > 0 && <Gallery {...props} />}
  </div>;
}

/** 选用当前版本的图并展示送审回执。参数 props 为 PaperProps，返回图库与原图对话框，无外抛异常。 */
function Gallery({ article, write, writable, busy }: PaperProps) {
  const [chosen, setChosen] = useState(new Set<string>());
  const [preview, setPreview] = useState<Art>();
  const dialog = useRef<HTMLDialogElement>(null);
  const selectable = writable && article.status === "completed";
  const ids: string[] = [];
  const tiles = [];

  /** 仅操作用户选中的图。参数 event 为复选框事件，无返回值或异常。 */
  function toggle(event: ChangeEvent<HTMLInputElement>) {
    const next = new Set(chosen);
    const { value, checked } = event.target;
    if (checked) next.add(value);
    else next.delete(value);
    setChosen(next);
  }
  /** 放大查看选中的素材。参数 event 为图片按钮事件，返回空，无异常。 */
  function zoom(event: MouseEvent<HTMLButtonElement>) {
    setPreview(article.images[Number(event.currentTarget.value)]);
    dialog.current?.showModal();
  }
  /** 关闭原图。无参数、返回值或异常。 */
  function close() {
    dialog.current?.close();
  }
  /** 只发送尚未成功的图片。无参数、返回值，错误由父组件显示。 */
  function adopt() {
    if (ids.length) void write("adopt", { image_ids: ids });
  }
  for (const [index, image] of article.images.entries()) {
    const checked = !image.asset_id && chosen.has(image.id);
    if (checked) ids.push(image.id);
    tiles.push(<figure key={image.id} className={checked ? "chosen" : ""}>
      <button className="studio-zoom" aria-label={"预览配图 " + image.position} value={index} onClick={zoom}>
        <img src={image.url} alt={image.caption} /><Maximize2 />
      </button>
      <figcaption>{image.caption}</figcaption>
      {image.asset_id ? <div className="studio-receipt"><span className="badge success"><Check />已送审</span><small className="mono">{image.asset_id}</small></div>
        : selectable && <label className="check"><input type="checkbox" checked={checked} disabled={!!busy} value={image.id} onChange={toggle} />选用配图 {image.position}</label>}
    </figure>);
  }
  return <section className="panel studio-gallery">
    <div className="panel-head"><h2><Picture />配图 {article.images.length} / {article.image_count}</h2>
      {selectable && <button className="primary" disabled={!ids.length || !!busy} onClick={adopt}><Send />确认送审（{ids.length}）</button>}
    </div>
    <div className="studio-images">{tiles}</div>
    <dialog ref={dialog} className="modal studio-lightbox" aria-label="配图预览">
      <div className="panel-head"><h2>配图 {preview?.position}</h2><button className="icon-btn" aria-label="关闭预览" onClick={close}><X /></button></div>
      {preview && <figure><img src={preview.url} alt={preview.caption} /><figcaption>{preview.caption}</figcaption></figure>}
    </dialog>
  </section>;
}

/** 读取历史快照和事件。参数 props 包含 PaperProps 与布尔值 metrics，返回记录元素，失败提供重试。 */
function Records({ article, metrics, refresh, busy, admin, write }: PaperProps & { metrics: boolean }) {
  const [history, setHistory] = useState<History>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  /** 读取当前文章的历史并隔离乱序响应。无参数，返回清理函数，无异常。 */
  function read() {
    const controller = new AbortController();
    setError("");
    /** 回读已持久化的版本和事件。无参数，返回 Promise<void>，失败提示重试。 */
    async function load() {
      try {
        const result = await api<History>("/api/articles/" + article.id + "/history", { signal: controller.signal });
        if (!controller.signal.aborted) setHistory(result);
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "历史读取失败");
      }
    }
    void load();
    /** 取消失效请求。无参数、返回值或异常。 */
    return function cancel() { controller.abort(); };
  }
  useEffect(read, [article.id, article.updated_at, attempt]);

  /** 同时更新度量与历史。无参数、返回值或异常。 */
  function reload() {
    setAttempt(attempt + 1);
    refresh();
  }
  const entries = [];
  if (metrics) {
    for (const event of history?.events ?? []) {
      // 增量文字已在稿件中合并，避免大量正文片段掩盖失败或退避信息。
      if (event.type === "text") continue;
      entries.push(<li key={event.seq} className={event.type === "failed" ? "danger" : event.type === "retry" ? "warning" : "info"}>
        <strong>V{event.version} · {nodeName(event.node)}</strong><time>{formatTime(event.created_at)}</time>
        <p>{event.message}</p>
      </li>);
    }
  } else {
    for (const draft of history?.versions ?? []) {
      entries.push(<details key={draft.version} className="inset">
        <summary>V{draft.version}　{draft.title}</summary>
        <small>{formatTime(draft.created_at)} · {draft.topic}</small>
        {draft.instruction && <p>改写要求　{draft.instruction}</p>}
        <p className="prose studio-body">{draft.body}</p>
      </details>);
    }
  }
  return <div className="stack">
    {metrics && <Billing {...{ article, admin, write, busy }} />}
    <div className="between"><h3><FileClock size={17} /> {metrics ? "节点事件" : "文稿快照"}</h3>
      <button className="small" onClick={reload} disabled={!!busy}>刷新记录</button></div>
    {error ? <p className="notice danger" role="alert">{error}</p> : !history ? <p className="loading">读取记录中…</p>
      : !entries.length ? <p className="muted">暂无记录。</p> : metrics ? <ol className="timeline">{entries}</ol> : entries}
  </div>;
}

/** 展示全部版本的调用与定价。参数包含 Article 稿件、管理员标识、写入函数与忙碌状态，返回计费详情，无异常。 */
function Billing({ article, admin, write, busy }: Pick<PaperProps, "article" | "admin" | "write" | "busy">) {
  /** 以调用版本登记回执。参数 event 为表单提交事件，返回空，异常由写入函数处理。 */
  function settle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void write("settle", {
      call: form.get("call"), version: Number(form.get("version")),
      cost_cents: Number(form.get("cost")), reference: form.get("reference"),
    });
  }
  const rows = [];
  let tokens = 0;
  let missing = 0;
  for (const call of article.metrics) {
    // 供应商没有给出用量时不能把零值解释为免费调用。
    if (call.usage_known) tokens += call.input_tokens + call.output_tokens;
    else missing++;
    rows.push(<details className="studio-call" key={call.request_id}>
      <summary>V{call.version} · {nodeName(call.node)}{call.position > 0 ? " " + call.position : ""}　{call.model}{"　"}
        <small><span className={call.error ? "error" : ""}>{callStates[call.status] ?? call.status}</span> · {call.elapsed_ms} ms · {bills[call.billing] ?? call.billing} {call.cost_cents == null ? "" : (call.cost_cents / 100).toFixed(2) + " USD"}</small>
      </summary>
      <dl className="kv"><dt>请求编号</dt><dd className="mono">{call.request_id}</dd>
        {call.provider_id && <><dt>供应商编号</dt><dd className="mono">{call.provider_id}</dd></>}
        <dt>执行</dt><dd>{engineName(call.mode, call.node === "images" ? "image" : "text")} · 第 {call.attempt} 次 · {callStates[call.status] ?? call.status}</dd>
        <dt>输入 / 输出</dt><dd>{call.usage_known ? call.input_tokens + " / " + call.output_tokens + " Token" : "未报告"}</dd>
        <dt>定价版本</dt><dd>{call.pricing_version || "未提供"}</dd>
        {call.error && <><dt>错误</dt><dd className="error">{call.error}</dd></>}
      </dl>
      {admin && ["pending", "estimated"].includes(call.billing) && call.status !== "running" &&
        <form className="stack inset" onSubmit={settle}>
          <input name="call" type="hidden" value={call.request_id} />
          <input name="version" type="hidden" value={call.version} />
          <label className="field">核实费用（美元分）<input required name="cost" type="number" min={0} max={10000000} step={1} /></label>
          <label className="field">上游凭证号<input required name="reference" minLength={3} maxLength={80} pattern="[A-Za-z0-9._\-]{3,80}" /></label>
          <button className="primary" disabled={!!busy}>确认核账</button>
        </form>}
    </details>);
  }
  return <div className="stack">
    <div className="inset">
      <strong>所有版本 · {rows.length} 次调用</strong>
      <p>{missing === rows.length ? "Token 用量未报告" : "已报告 " + tokens + " Token"}{missing > 0 && missing < rows.length && "，另有 " + missing + " 次未报告"}</p>
      <p>已记录 {(article.cost_cents / 100).toFixed(2)} {article.currency}　待核账 {article.pending_costs} 笔</p>
      <small className="mono">请求号 {article.request_id}</small>
    </div>
    {rows.length > 0 && <div>{rows}</div>}
  </div>;
}
