import { useEffect, useMemo, useRef, useState } from "react";

import type { TaskPlan } from "../api/types";
import { useT } from "../i18n";
import {
  analyzePlanDraft, planDraftChanges, serializePlanDraft, taskOverrides, type PlanTask,
} from "../lib/planDraft";
import { PlanDraftGraphHost } from "./GraphHost";
import { Badge, Notice, StatCells } from "./ui";
import "../styles/plan-editor.css";

type DraftHistory = { previous: PlanTask[][]; tasks: PlanTask[]; next: PlanTask[][] };

export function PlanEditor({ runId, base, stale, onClose, onApply, onPrepareFeedback }: {
  runId: string;
  base: TaskPlan;
  stale: boolean;
  onClose: () => void;
  onApply?: (overrides: ReturnType<typeof taskOverrides>) => Promise<string | null>;
  onPrepareFeedback?: (text: string) => void;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [history, setHistory] = useState<DraftHistory>({ previous: [], tasks: base.tasks, next: [] });
  const [selectedId, setSelectedId] = useState(base.tasks[0]?.task_id);
  const [original, setOriginal] = useState(false);
  const [edgeError, setEdgeError] = useState("");
  const [copyMessage, setCopyMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const tasks = original ? base.tasks : history.tasks;
  const selected = tasks.find(task => task.task_id === selectedId);
  const draftModel = useMemo(() => analyzePlanDraft(history.tasks), [history.tasks]);
  const originalModel = useMemo(() => analyzePlanDraft(base.tasks), [base.tasks]);
  const model = original ? originalModel : draftModel;
  const changes = useMemo(() => planDraftChanges(base, history.tasks), [base, history.tasks]);
  const canPrepare = !stale && changes.length > 0 && draftModel.problems.length === 0;

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  function replaceTasks(next: PlanTask[]) {
    setHistory(history => ({ previous: [...history.previous, history.tasks], tasks: next, next: [] }));
    setEdgeError("");
    setCopyMessage("");
    setSaveError("");
  }

  function updateTask(id: string, update: Partial<Pick<PlanTask, "objective" | "max_cycles">>) {
    replaceTasks(history.tasks.map(task => task.task_id === id ? { ...task, ...update } : task));
  }

  function changeDependency(source: string, target: string, add: boolean) {
    if (original || stale) return;
    const targetTask = history.tasks.find(task => task.task_id === target);
    if (!targetTask || !history.tasks.some(task => task.task_id === source)) return;
    const prior = targetTask.depends_on ?? [];
    if (add === prior.includes(source)) return;
    const dependencies = add ? [...prior, source] : prior.filter(id => id !== source);
    const next = history.tasks.map(task => task.task_id === target ? { ...task, depends_on: dependencies } : task);
    if (add && analyzePlanDraft(next).cyclic) {
      setEdgeError(t("无法添加 {source} → {target}，这会形成循环。", { source, target }));
      return;
    }
    replaceTasks(next);
  }

  function step(redo: boolean) {
    setHistory(current => {
      const stack = redo ? current.next : current.previous;
      const tasks = stack.at(-1);
      if (!tasks) return current;
      return redo
        ? { previous: [...current.previous, current.tasks], tasks, next: stack.slice(0, -1) }
        : { previous: stack.slice(0, -1), tasks, next: [...current.next, current.tasks] };
    });
    setEdgeError("");
    setCopyMessage("");
  }

  async function copyChanges() {
    try {
      await navigator.clipboard.writeText(serializePlanDraft(base, changes));
      setCopyMessage(t("已复制计划修改配置"));
    } catch {
      setCopyMessage(t("无法写入剪贴板。"));
    }
  }

  async function applyEdits() {
    if (!onApply || !canPrepare || saving) return;
    setSaving(true);
    setSaveError("");
    const error = await onApply(taskOverrides(changes));
    if (error === null) {
      onClose();
      return;
    }
    setSaveError(error);
    setSaving(false);
  }

  return (
    <dialog className="plan-editor" ref={dialog} onClose={onClose} aria-labelledby="plan-editor-title"
      onCancel={event => { if (saving) event.preventDefault(); }}>
      <header className="plan-editor-head">
        <div>
          <h2 className="dialog-title" id="plan-editor-title">{t("编辑任务计划")}</h2>
          <span className="card-note">TaskPlan v{base.version} · <code>{base.content_hash.slice(0, 19)}</code></span>
        </div>
        <button className="btn" type="button" disabled={saving}
          onClick={() => dialog.current?.close()}>{t("关闭编辑器")}</button>
      </header>

      <div className="plan-editor-body" inert={saving}>
        {stale && <Notice level="warn">{t("计划版本或审批状态已变化。请重新打开最新计划。")}</Notice>}
        <div className="plan-editor-toolbar">
          <div role="group" className="plan-editor-actions" aria-label={t("计划对照")}>
            <button type="button" className="btn" aria-pressed={original}
              onClick={() => setOriginal(true)}>{t("Agent 初稿")}</button>
            <button type="button" className="btn" aria-pressed={!original}
              onClick={() => setOriginal(false)}>{t("人工草稿")}</button>
          </div>
          {!original && <div className="plan-editor-actions">
            <button className="btn" type="button" disabled={!history.previous.length || stale}
              onClick={() => step(false)}>{t("撤销")}</button>
            <button className="btn" type="button" disabled={!history.next.length || stale}
              onClick={() => step(true)}>{t("重做")}</button>
          </div>}
          <div className="plan-editor-actions">
            <StatCells items={[
              { label: t("计划波次"), value: String(model.waves) },
              { label: t("单波最多任务（推算）"), value: String(model.peak) },
            ]} />
          </div>
        </div>
        <div className="plan-editor-grid">
          <section className="plan-editor-canvas" aria-label={t("计划草稿画布")}>
            {!original && <p className="card-note">{t("拖动任务块调整布局，拖动连接点添加依赖。移除依赖可在右侧操作。")}</p>}
            <PlanDraftGraphHost
              key={original ? "base" : "draft"}
              runId={runId}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onConnect={!original && !stale ? (source, target) => changeDependency(source, target, true) : undefined}
              nodes={tasks.map(task => ({
                id: task.task_id, title: task.title, layer: model.layers.get(task.task_id) ?? 0,
                status: "planned", tone: "planned", meta: task.role + " · " + task.kind,
                statusText: t(original ? "初稿" : "草稿"), ariaLabel: task.task_id,
              }))}
              edges={tasks.flatMap(task => (task.depends_on ?? []).map(source => ({ source, target: task.task_id })))}
              ariaLabel={t("计划任务依赖图")}
            />
            {edgeError && <p role="alert" className="plan-editor-error">{edgeError}</p>}
          </section>
          {selected && <section className="plan-editor-inspector" aria-label={t("任务检查器")}>
            <label>
              {t("选择任务")}
              <select className="field" value={selected.task_id} onChange={event => setSelectedId(event.target.value)}>
                {tasks.map(task => <option key={task.task_id} value={task.task_id}>{task.task_id} · {task.title}</option>)}
              </select>
            </label>
            <label>
              {t("任务目标")}
              <textarea className="field" rows={3} value={selected.objective} readOnly={original || stale}
                onChange={event => updateTask(selected.task_id, { objective: event.target.value })} />
            </label>
            <label>
              {t("最大修复循环次数")}
              <input className="field" type="number" min={1} max={5} step={1} value={selected.max_cycles}
                readOnly={original || stale}
                onChange={event => updateTask(selected.task_id, { max_cycles: Number(event.target.value) })} />
            </label>
            <fieldset className="plan-editor-dependencies" disabled={original || stale}>
              <legend>{t("前置任务")}</legend>
              <div>
                {tasks.filter(task => task.task_id !== selected.task_id).map(task => (
                  <label key={task.task_id}>
                    <input type="checkbox" checked={(selected.depends_on ?? []).includes(task.task_id)}
                      onChange={event => changeDependency(task.task_id, selected.task_id, event.target.checked)} />
                    <span>{task.task_id} · {task.title}</span>
                  </label>
                ))}
              </div>
            </fieldset>
            <details>
              <summary>{t("写入范围与验收条件")}</summary>
              <ul className="spec-list">
                {selected.write_scope.map(path => <li key={path}><code>{path}</code></li>)}
                {selected.acceptance_checks.map(check => <li key={check.id}>{check.description}</li>)}
              </ul>
            </details>
          </section>}
        </div>

        <section className="plan-editor-diff" aria-labelledby="plan-editor-diff-title">
          <h3 className="card-title" id="plan-editor-diff-title">{t("相对初稿的变更")}</h3>
          {draftModel.problems.length > 0 && <Notice level="bad">
            <ul className="spec-list">{draftModel.problems.map(problem => <li key={problem}>{problem}</li>)}</ul>
          </Notice>}
          {changes.length === 0 ? <p className="card-note">{t("草稿暂无任务变更。")}</p> :
            <ul className="spec-list">
              {changes.map(({ task, prior, added, removed, changes: update }) => (
                <li key={task.task_id}>
                  <strong>{task.task_id} · {task.title}</strong>
                  {added.map(source => <div key={source}><Badge variant="ok">{t("新增依赖")}</Badge> {source} → {task.task_id}</div>)}
                  {removed.map(source => <div key={source}><Badge variant="warn">{t("移除依赖")}</Badge> {source} → {task.task_id}</div>)}
                  {update.max_cycles !== undefined && <div>{t("最大修复循环次数")} {prior.max_cycles} → {task.max_cycles}</div>}
                  {update.objective !== undefined && <div>{t("任务目标")} <del>{prior.objective}</del> → {update.objective}</div>}
                </li>
              ))}
            </ul>}
        </section>
      </div>

      <footer className="plan-editor-foot">
        <p className="card-note">{onApply
          ? t("保存时校验依赖和写入范围。批准新版计划后，工作流按保存的依赖执行实现与测试。")
          : onPrepareFeedback ? t("提交后的修订会由 Agent 重新生成，生成的计划需要重新审批。")
          : t("对蓝图的改动保存在当前草稿中，可复制修改配置。")}</p>
        {saveError && <p className="plan-editor-error" role="alert">{saveError}</p>}
        <div className="plan-editor-actions">
          {copyMessage && <span role="status">{copyMessage}</span>}
          <button className="btn" type="button" disabled={saving || changes.length === 0}
            onClick={() => void copyChanges()}>{t("复制修改配置")}</button>
          {onPrepareFeedback && (
            <button className="btn" type="button" disabled={!canPrepare || saving}
              onClick={() => onPrepareFeedback(t("请在保持已确认需求和设计约束的前提下，核对以下任务计划差异并重新生成计划。\n{changes}", {
                changes: serializePlanDraft(base, changes),
              }))}>{t("填入修订意见")}</button>
          )}
          {onApply && (
            <button className="btn btn-primary" type="button" disabled={!canPrepare || saving}
              onClick={() => void applyEdits()}>
              {saving ? t("正在保存计划…") : t("校验并保存新版计划")}
            </button>
          )}
        </div>
      </footer>
    </dialog>
  );
}
