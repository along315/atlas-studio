import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type MouseEvent } from "react";
import { Check, CircleAlert, Clipboard, FileClock, Image as Picture, LoaderCircle, Maximize2, PenLine, RotateCcw, Send, WandSparkles, X } from "lucide-react";
import { api } from "./api";

export type Operation = "" | "resume" | "rewrite" | "adopt" | "settle" | "rollback";
type Version = {
  from_version?: number | null; from_node?: string; images?: Art[]; nodes?: string[];
  version: number; title: string; body: string; topic: string; created_at: string; instruction?: string };
type Art = { origin?: "provider" | "local" | "legacy"; adopted_by?: string; adopted_at?: string; id: string; position: number; caption: string; url: string; asset_id: string | null };
type Metric = {
  first_token_ms?: number | null; routing_reason?: string; stream_mode?: string; settlement_reference?: string; settled_at?: string; settled_by?: string; original_cents?: number | null; acknowledged_by?: string; acknowledged_at?: string;
  request_id: string; version: number; node: string; position: number; model: string; mode: string;
  attempt: number; status: string; input_tokens: number; output_tokens: number; elapsed_ms: number;
  cost_cents: number | null; billing: string; pricing_version: string; error: string; provider_id: string; usage_known: boolean;
};
export type Article = Version & {
  product_name?: string; product_details?: string; image_brief?: string; purpose?: string;
  stream_mode: "live" | "snapshot"; image_origin: "provider" | "local" | "legacy"; demo?: boolean; charge_review_ids?: string[]; confirmed_cents: number; estimated_cents: number;
  id: string; request_id: string; brief: string; product_id: string; tone: string; image_count: number;
  complexity: string; status: "queued" | "running" | "failed" | "completed"; node: string; error: string;
  updated_at: string; images: Art[]; metrics: Metric[]; cost_cents: number; currency: string;
  pending_costs: number; model_mode: string; image_mode: string;
};
export type StudioEvent = { source?: "live" | "snapshot"; article?: Article; seq: number; type: string; node: string; message: string; version: number; created_at: string };
type History = { events: StudioEvent[]; versions: Version[] };
type PaperProps = {
  production?: boolean;
  article: Article; busy: string; liveNode: string; delta: string; streamInfo: string; writable: boolean; admin: boolean;
  write: (action: Operation, data: Record<string, unknown>, wait?: boolean) => Promise<void>; refresh: () => void;
};
const states = { queued: "排队中", running: "生成中", failed: "已失败", completed: "已完成" };
const colors = { queued: "neutral", running: "info", failed: "danger", completed: "success" };
const nodes: Record<string, string> = { topic: "选题", writing: "写作", images: "配图", workflow: "编排" };
const bills: Record<string, string> = { offline: "离线", estimated: "估算", pending: "待核账", confirmed: "已确认", free: "免费" };
const callStates: Record<string, string> = { running: "执行中", success: "成功", failed: "失败", interrupted: "已中断" };
const complexities: Record<string, string> = { auto: "自动判断", simple: "简单任务", complex: "复杂任务" };
const purposes: Record<string, string> = { guide: "使用指南", detail: "商品详情", promo: "推广文案" };
const engines: Record<string, string> = { stream: "流式模型", gateway: "模型网关", openai: "兼容接口", cli: "本地 CLI", appkey: "AppKey 接口", invalid: "配置无效" };

/** 根据来源 source（字符串）和通道 channel（文字或图片）返回引擎中文名，未知来源保留原值，无异常。 */
export function engineName(source: string, channel: "text" | "image"): string {
  // 同一个离线标识在两种通道中分别表示模板写作与本地绘图，不能把插画归到文字模型名下。
  if (source === "offline") return channel === "image" ? "本地绘制" : "离线模板";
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
  const keys = article.image_count ? ["topic", "writing", "images"] : ["topic", "writing"];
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
  const { article, busy, liveNode, delta, streamInfo, writable } = props;
  const [acknowledged, setAcknowledged] = useState("");
  const [tab, setTab] = useState("稿件预览");
  const [copyInfo, setCopyInfo] = useState("");
  const [instruction, setInstruction] = useState("");
  const done = article.status === "completed";
  const failed = article.status === "failed";
  const active = !done && !failed;
  const blocked = needsSettlement(article);
  const charges = article.charge_review_ids ?? [];
  const amounts = [];
  const fingerprint = [];
  for (const call of article.metrics) {
    if (call.version !== article.version || !charges.includes(call.request_id) || call.cost_cents == null) continue;
    fingerprint.push([call.request_id, call.billing, call.cost_cents]);
    amounts.push(<div key={call.request_id}>{nodeName(call.node)} · {bills[call.billing] ?? call.billing} {money(call.cost_cents)}
      <small className="mono">{call.request_id}</small></div>);
  }
  // 确认仅对眼前这组请求及金额生效，核账修订或恢复后出现新费用必须再次核对。
  const signature = JSON.stringify([article.id, article.version, fingerprint]);
  const unconfirmed = charges.length > 0 && (amounts.length !== charges.length || acknowledged !== signature);
  const restricted = props.production !== false && (article.demo !== false || article.model_mode === "offline" ||
    (article.image_count > 0 && article.image_origin !== "provider"));
  const canGenerate = writable && !blocked && !restricted && props.production !== undefined;
  /** 确认本次需要复核的调用集合。参数 event 为复选框事件，返回空，无异常。 */
  function acknowledge(event: ChangeEvent<HTMLInputElement>) {
    setAcknowledged(event.currentTarget.checked ? signature : "");
  }
  /** 为会再次产生费用的操作附上已确认的请求编号。参数 action 为 Operation、data 为请求参数字典，返回 Promise<void>，错误由父组件展示。 */
  async function write(action: Operation, data: Record<string, unknown>) {
    if (action === "settle") return props.write(action, data);
    if (!canGenerate || unconfirmed || busy) return;
    setAcknowledged("");
    await props.write(action, charges.length ? { ...data, acknowledged_call_ids: charges } : data);
  }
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
        {canGenerate && <button disabled={!!busy || unconfirmed} onClick={resume}><RotateCcw />恢复创作</button>}</div>}
      {restricted && props.production !== undefined && <p className="notice warning">当前环境不允许再次执行此来源的稿件。</p>}
      {canGenerate && !active && charges.length > 0 && <div className="notice warning studio-charges">
        <strong>失败调用费用 · {charges.length} 笔</strong>{amounts}
        {amounts.length === charges.length ? <label className="check">
          <input type="checkbox" checked={!unconfirmed} disabled={!!busy} onChange={acknowledge} />
          已核对以上费用，确认继续生成可能再次计费
        </label> : <p role="alert">费用明细不完整，请刷新稿件后核对。</p>}
      </div>}
      {blocked && <p className="notice warning">本版有未确认扣费，请管理员先在「运行明细」中核账。</p>}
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
          <p className="muted">{article.product_name} {article.product_id} · {purposes[article.purpose ?? ""] || "文稿"} · {formatTime(article.updated_at)}</p>
          <div className="actions"><span className="tag">{engineName(article.model_mode, "text")}</span>
            {article.demo && <span className="badge warning">演示稿</span>}
            <span className="tag">{article.stream_mode === "live" ? active && delta && !article.body ? "实时预览 · 未定稿" : "流式生成" : "成稿展示"}</span>
            <span className="tag">{article.image_count ? imageLabel(article.image_origin) : "纯文字"}</span>
            {article.from_version != null && <span className="tag">源自 V{article.from_version} · {nodeName(article.from_node || "")}</span>}
          </div>
          {article.images[0] && <img className="cover" src={article.images[0].url} alt={article.images[0].caption} />}
          {body && <p className="studio-body">{body}</p>}
        </article>
        <details className="studio-original">
          <summary>简报与选题</summary>
          <dl className="kv"><dt>创作简报</dt><dd>{article.brief}</dd><dt>选题</dt><dd>{article.topic || "未生成"}</dd>
            {article.product_details && <><dt>商品资料</dt><dd>{article.product_details}</dd></>}
            {article.image_brief && <><dt>配图要求</dt><dd>{article.image_brief}</dd></>}
            {article.instruction && <><dt>改写要求</dt><dd>{article.instruction}</dd></>}
            <dt>模型路由</dt><dd>{singleModel(article.model_mode) ? "按部署模型" : complexities[article.complexity] ?? article.complexity}</dd>
            <dt>生成模式</dt><dd>文字 {engineName(article.model_mode, "text")} · 配图 {engineName(article.image_mode, "image")}</dd></dl>
        </details>
        {canGenerate && (done || failed) && article.body && <details className="studio-original">
          <summary><PenLine size={16} /> 修改文稿</summary>
          <form className="stack" onSubmit={rewrite}>
            <label className="field">改写要求<textarea required minLength={2} maxLength={600} value={instruction} disabled={!!busy}
              onChange={edit} placeholder="例如，按操作顺序整理成清单，语气更轻松。" /></label>
            <div className="between"><small>沿用选题，重新生成正文{article.image_count ? "和配图" : ""}。</small>
              <button className="primary" disabled={!!busy || unconfirmed || instruction.trim().length < 2}><WandSparkles />生成新版本</button></div>
          </form>
        </details>}
      </div> : <Records {...props} write={write} writable={!!canGenerate && !unconfirmed} metrics={tab === "运行明细"} />}
    </section>
    {tab === "稿件预览" && article.images.length > 0 && <Gallery {...props} />}
  </div>;
}

/** 选用当前版本的图并展示送审回执。参数 props 为 PaperProps，返回图库与原图对话框，无外抛异常。 */
function Gallery({ article, write, writable, busy, production }: PaperProps) {
  const [chosen, setChosen] = useState(new Set<string>());
  const [preview, setPreview] = useState<Art>();
  const dialog = useRef<HTMLDialogElement>(null);
  const selectable = writable && article.status === "completed" && production !== undefined &&
    (!production || (article.demo === false && article.model_mode !== "offline" && article.image_origin === "provider" && !!article.product_name && !!article.product_id));
  // 不接受缺失来源的图。线上仍须由服务端在最终投递边界复核。
  const allowLocal = production === false;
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
    const origin = image.origin;
    const canSend = selectable && (origin === "provider" || (allowLocal && origin === "local"));
    const checked = canSend && !image.asset_id && chosen.has(image.id);
    if (checked) ids.push(image.id);
    tiles.push(<figure key={image.id} className={checked ? "chosen" : ""}>
      <button className="studio-zoom" aria-label={"预览配图 " + image.position} value={index} onClick={zoom}>
        <img src={image.url} alt={image.caption} /><Maximize2 />
      </button>
      <figcaption>{imageLabel(origin)} · {image.caption}</figcaption>
      {image.asset_id ? <div className="studio-receipt"><span className="badge success"><Check />已送审</span><small className="mono">{image.asset_id}</small>
          <small>{image.adopted_by} {image.adopted_at && formatTime(image.adopted_at)}</small></div>
        : canSend && <label className="check"><input type="checkbox" checked={checked} disabled={!!busy} value={image.id} onChange={toggle} />选用配图 {image.position}</label>}
    </figure>);
  }
  return <section className="panel studio-gallery">
    <div className="panel-head"><h2><Picture />配图 {article.images.length} / {article.image_count}</h2>
      {selectable && (article.image_origin === "provider" || allowLocal) && <button className="primary" disabled={!ids.length || !!busy} onClick={adopt}><Send />确认送审（{ids.length}）</button>}
    </div>
    {article.image_origin === "local" && <p className="notice warning">{allowLocal ? "本地绘制的演示插画，仅供非生产环境验收。" : "本地绘制的插画不可送至生产素材库。"}</p>}
    <div className="studio-images">{tiles}</div>
    <dialog ref={dialog} className="modal studio-lightbox" aria-label="配图预览">
      <div className="panel-head"><h2>配图 {preview?.position}</h2><button className="icon-btn" aria-label="关闭预览" onClick={close}><X /></button></div>
      {preview && <figure><img src={preview.url} alt={preview.caption} /><figcaption>{preview.caption}</figcaption></figure>}
    </dialog>
  </section>;
}

/** 读取历史快照和事件。参数 props 包含 PaperProps 与布尔值 metrics，返回记录元素，失败提供重试。 */
function Records({ article, metrics, refresh, busy, admin, write, writable }: PaperProps & { metrics: boolean }) {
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
      // 无图工作流也可能经过编排器的配图分支，跳过该节点时不能让用户以为发生了生图调用。
      const note = event.node === "images" && !article.image_count && event.message === "正在生成配图" ? "纯文字任务，无需配图" : event.message;
      entries.push(<li key={event.seq} className={event.type === "failed" ? "danger" : event.type === "retry" ? "warning" : "info"}>
        <strong>V{event.version} · {nodeName(event.node)}</strong><time>{formatTime(event.created_at)}</time>
        <p>{note}</p>
      </li>);
    }
  } else {
    for (const draft of history?.versions ?? []) {
      entries.push(<details key={draft.version} className="inset">
        <summary>V{draft.version}　{draft.title}</summary>
        <small>{formatTime(draft.created_at)} · {draft.topic}</small>
        {draft.instruction && <p>改写要求　{draft.instruction}</p>}
        <p className="prose studio-body">{draft.body}</p>
        <Snapshot draft={draft} {...{ article, writable, write, busy }} />
      </details>);
    }
  }
  return <div className="stack">
    {metrics && <><NodeTotals article={article} attempt={attempt} /><Billing {...{ article, admin, write, busy }} /></>}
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
        {call.routing_reason && <><dt>路由依据</dt><dd>{call.routing_reason}</dd></>}
        {call.stream_mode && <><dt>输出模式</dt><dd>{call.stream_mode === "live" ? "模型实时增量" : "成稿展示"}</dd></>}
        {call.first_token_ms != null && <><dt>正文首字</dt><dd>{call.first_token_ms} ms</dd></>}
        {admin && call.settlement_reference && <><dt>核账凭证</dt><dd>{call.settlement_reference}<br />
          {call.settled_by} {call.settled_at && formatTime(call.settled_at)}</dd></>}
        {call.acknowledged_at && <><dt>再次计费确认</dt><dd>{call.acknowledged_by} {formatTime(call.acknowledged_at)}</dd></>}
        {call.settled_at && <><dt>核账前费用</dt><dd>{money(call.original_cents)}</dd></>}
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
      <p>已确认 {money(article.confirmed_cents)} · 估算 {money(article.estimated_cents)} · 待核账 {article.pending_costs} 笔</p>
      <small className="mono">请求号 {article.request_id}</small>
    </div>
    {rows.length > 0 && <div>{rows}</div>}
  </div>;
}

/** 读取图片生成来源。参数 origin 为可选字符串，返回可见标签，不推断缺失来源，无异常。 */
function imageLabel(origin?: string) {
  return origin === "provider" ? "外部服务生成" : origin === "local" ? "本地绘制" : "来源未报告";
}

/** 检查当前版本是否有失败且扣费未明的调用。参数 article 为 Article，返回布尔值，无异常。 */
function needsSettlement(article: Article) {
  for (const metric of article.metrics) {
    if (metric.version === article.version && metric.billing === "pending" && !["success", "running"].includes(metric.status)) return true;
  }
  return false;
}

/** 格式化美元分。参数 cents 为整数或空值，返回金额字符串，无异常。 */
function money(cents?: number | null) {
  return cents == null ? "未报告" : (cents / 100).toFixed(2) + " USD";
}

type SnapshotProps = Pick<PaperProps, "article" | "busy" | "writable" | "write"> & { draft: Version };

/** 展示指定版本的原图、来源、可选节点并按当前版本回滚。参数 props 为 SnapshotProps，返回页面片段，异常由写入方展示。 */
function Snapshot({ article, busy, writable, write, draft }: SnapshotProps) {
  const [node, setNode] = useState("");
  const targets = [];
  const pictures = [];
  for (const target of draft.nodes ?? []) {
    if (!["topic", "writing", "images"].includes(target)) continue;
    targets.push(<option value={target} key={target}>{nodeName(target)}</option>);
  }
  for (const image of draft.images ?? []) {
    pictures.push(<figure key={image.id}>
      <a href={image.url} target="_blank" rel="noopener noreferrer"><img loading="lazy" alt={image.caption} src={image.url} /></a>
      <figcaption>{image.position} · {imageLabel(image.origin)} · {image.caption}</figcaption>
      {image.asset_id && <small>已送审 {image.asset_id} · {image.adopted_by} {image.adopted_at && formatTime(image.adopted_at)}</small>}
    </figure>);
  }

  /** 切换重做范围。参数 event 为选择事件，返回空，无异常。 */
  function choose(event: ChangeEvent<HTMLSelectElement>) { setNode(event.target.value); }
  /** 基于不可变历史新建版本。参数 event 为表单事件，返回空，错误由写入逻辑处理。 */
  function rollback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!node || busy) return;
    const data = new FormData(event.currentTarget);
    void write("rollback", { source_version: draft.version, node, instruction: String(data.get("instruction") ?? "").trim() });
  }
  return <div className="stack studio-snapshot">
    {draft.from_version != null && <small>源自 V{draft.from_version} · 从{nodeName(draft.from_node || "")}重做</small>}
    {!!pictures.length && <div className="studio-images">{pictures}</div>}
    {writable && !needsSettlement(article) && ["completed", "failed"].includes(article.status) && targets.length > 0 &&
      <form className="stack" onSubmit={rollback}>
        <label className="field">重做起点<select value={node} required onChange={choose} disabled={!!busy}>
          <option value="" disabled>选择历史节点</option>{targets}
        </select></label>
        <label className="field">调整意见<textarea name="instruction" disabled={!!busy} maxLength={600} rows={2} /></label>
        {node && <small>{node === "topic" ? "重新选题和写作" : node === "writing" ? "沿用该版选题，重新写作" : "保留该版正文，仅重做配图"}
          {article.image_count > 0 && node !== "images" ? "并重新配图" : ""}。新调用可能计费，旧稿保留。</small>}
        <button className="primary" disabled={!!busy || !node}><RotateCcw />从 V{draft.version} 创建新版本</button>
      </form>}
  </div>;
}

type Aggregate = Pick<Metric, "version" | "node" | "input_tokens" | "output_tokens" | "elapsed_ms"> &
  Pick<Article, "confirmed_cents" | "estimated_cents" | "pending_costs"> & { calls: number; errors: number; error_rate: number };

/** 按版本和节点回读服务端统计。参数 article 为 Article，attempt 为刷新序号，返回表格或错误提示，无外抛异常。 */
function NodeTotals({ article, attempt }: { article: Article; attempt: number }) {
  const [rows, setRows] = useState<Aggregate[]>();
  const [error, setError] = useState("");

  /** 监听本次稿件变化。无参数，返回撤销函数，无异常。 */
  function fetchTotals() {
    const controller = new AbortController();
    /** 读取节点聚合，区分未知和零。无参数，返回 Promise<void>，异常保留在统计区。 */
    async function load() {
      setError("");
      try {
        const result = await api<{ items: Aggregate[] }>("/api/articles/" + article.id + "/metrics", { signal: controller.signal });
        if (!controller.signal.aborted) setRows(result.items);
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "读取节点统计失败");
      }
    }
    void load();
    /** 取消旧请求。无参数和返回值，无异常。 */
    return function cancel() { controller.abort(); };
  }
  useEffect(fetchTotals, [article.id, article.updated_at, article.cost_cents, article.pending_costs, attempt]);
  if (error) return <p role="alert" className="notice danger">{error}</p>;
  if (!rows) return <p role="status">正在汇总调用…</p>;
  if (!rows.length) return <p>暂无调用。</p>;
  const items = [];
  for (const row of rows) {
    let known = true;
    for (const call of article.metrics) {
      if (call.node === row.node && call.version === row.version && !call.usage_known) known = false;
    }
    items.push(<tr key={row.version + row.node}>
      <th scope="row">V{row.version} · {nodeName(row.node)}</th>
      <td>{row.errors} / {row.calls} · {Number((row.error_rate * 100).toFixed(2))}%</td>
      <td>{known ? row.input_tokens + " / " + row.output_tokens : "未完整报告"}</td><td>{row.elapsed_ms} ms</td>
      <td>{money(row.confirmed_cents)}</td><td>{money(row.estimated_cents)}</td><td>{row.pending_costs}</td>
    </tr>);
  }
  return <div className="table-wrap"><table aria-label="节点调用汇总">
    <thead><tr><th>版本与节点</th><th>错误 / 调用</th><th>输入 / 输出 Token</th><th>累计耗时</th><th>已确认</th><th>估算</th><th>待核账</th></tr></thead>
    <tbody>{items}</tbody></table></div>;
}
