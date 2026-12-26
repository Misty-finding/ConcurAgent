import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, errorText } from "../api";
import type { Inspection, Mode } from "../api";
import { Notice, Panel, Status } from "../ui";

type Props = {
  mode: Mode; inspection: Inspection | null;
  onInspection: (value: Inspection | null) => void; onPlan: () => void;
};

export function ProjectsPage({ mode, inspection, onInspection, onPlan }: Props) {
  const [path, setPath] = useState("");
  const [suite, setSuite] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);

  async function inspect(event: FormEvent) {
    event.preventDefault();
    if (mode === "offline" || pending.current || !path.trim()) return;
    pending.current = true;
    setBusy(true);
    setError("");
    onInspection(null);
    try {
      onInspection(await api.inspect(path.trim(), suite));
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return <div className="page-stack">
    <Panel title="本地项目预检">
      <p>预检仅读取本地项目元数据，不修改源目录、不启动容器、不执行分析、不请求模型。</p>
      <form className="form-grid" onSubmit={inspect}>
        <label>本地绝对路径
          <input className="mono" value={path} onChange={(event) => setPath(event.target.value)}
            placeholder="D:\Projects\example" autoComplete="off" required maxLength={32767} disabled={busy} />
        </label>
        <label className="checkbox"><input type="checkbox" checked={suite} disabled={busy}
          onChange={(event) => setSuite(event.target.checked)} /> 使用 GroupBuy Suite 适配器</label>
        <div><button className="primary" disabled={mode === "offline" || busy || !path.trim()}>
          {busy ? "正在预检…" : "读取预检"}</button></div>
      </form>
      {mode === "offline" && <Notice>连接 BFF 后可读取项目。计划页提供静态流程与配置。</Notice>}
      {error && <Notice>{error}</Notice>}
    </Panel>
    {inspection && <Panel title="最近一次预检 · BFF 返回">
      {"project_id" in inspection ? <>
        <dl className="facts">
          <dt>项目路径</dt><dd><code>{inspection.resolved_root}</code></dd>
          <dt>元数据 SHA</dt><dd><code>{inspection.metadata_digest}</code></dd>
          <dt>Java / Spring Boot</dt><dd>{inspection.java_level?.value ?? "未识别"} / {inspection.spring_boot?.value ?? "未识别"}</dd>
          <dt>构建文件 / 模块 / 历史材料</dt><dd>{inspection.build_files.length} / {inspection.modules.length} / {inspection.evidence_sources.length}</dd>
          <dt>清点范围</dt><dd>{inspection.partial ? <Status value="partial" /> : "本地元数据"}</dd>
        </dl>
        {inspection.gaps.length > 0 && <ul>{inspection.gaps.map((gap, index) => <li key={index}>{gap}</li>)}</ul>}
      </> : <>
        <p>识别到 {inspection.units.length} 个分析单元，{inspection.gaps.length} 个清点缺口。</p>
        {inspection.gaps.length > 0 && <ul>{inspection.gaps.map((gap, index) =>
          <li key={index}>{gap.code} · <code>{gap.path}</code></li>)}</ul>}
      </>}
      <button type="button" onClick={onPlan}>查看计划与清单 →</button>
    </Panel>}
  </div>;
}
