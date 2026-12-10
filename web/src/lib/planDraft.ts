import type { TaskPlan } from "../api/types";
import { tr } from "../i18n";

export type PlanTask = TaskPlan["tasks"][number];

export function analyzePlanDraft(tasks: PlanTask[]) {
  const layers = new Map<string, number>();
  const ancestors = new Map<string, Set<string>>();
  const byId = new Map(tasks.map(task => [task.task_id, task]));
  const problems: string[] = [];
  const pending = new Map(byId);
  for (const task of tasks) {
    for (const dependency of task.depends_on ?? []) {
      if (!byId.has(dependency)) {
        problems.push(tr("{task} 引用了不存在的前置任务 {dependency}", { task: task.task_id, dependency }));
      }
    }
    if (!task.objective.trim()) {
      problems.push(tr("{task} 的任务目标不能为空", { task: task.task_id }));
    }
    if (!Number.isInteger(task.max_cycles) || task.max_cycles < 1 || task.max_cycles > 5) {
      problems.push(tr("{task} 的修复次数须为 1–5 的整数", { task: task.task_id }));
    }
  }

  while (pending.size) {
    const before = pending.size;
    for (const [id, task] of pending) {
      const dependencies = (task.depends_on ?? []).filter(dependency => byId.has(dependency));
      if (!dependencies.every(dependency => layers.has(dependency))) continue;
      const required = new Set<string>();
      let layer = 0;
      for (const dependency of dependencies) {
        required.add(dependency);
        for (const ancestor of ancestors.get(dependency) ?? []) required.add(ancestor);
        layer = Math.max(layer, (layers.get(dependency) ?? 0) + 1);
      }
      layers.set(id, layer);
      ancestors.set(id, required);
      pending.delete(id);
    }
    if (pending.size === before) break;
  }
  const cyclic = pending.size > 0;
  if (cyclic) problems.push(tr("任务依赖形成循环，需移除其中一条依赖。"));

  const waves = new Map<number, number>();
  for (const wave of layers.values()) waves.set(wave, (waves.get(wave) ?? 0) + 1);
  const ordered = tasks.map(task => ({
    ...task,
    paths: task.write_scope.map(path => path.replaceAll("\\", "/").replace(/^(\.\/)+|\/+$/g, "")),
  }));
  if (!cyclic) {
    for (const [index, task] of ordered.entries()) {
      for (const other of ordered.slice(index + 1)) {
        if (ancestors.get(task.task_id)?.has(other.task_id) || ancestors.get(other.task_id)?.has(task.task_id)) continue;
        const conflict = task.paths.some(left => other.paths.some(right =>
          left === right || left.startsWith(right + "/") || right.startsWith(left + "/")));
        if (conflict) {
          problems.push(tr("可并行任务 {first} 和 {second} 的写入范围重叠", {
            first: task.task_id, second: other.task_id,
          }));
        }
      }
    }
  }
  return { layers, cyclic, problems, waves: waves.size, peak: Math.max(0, ...waves.values()) };
}

export function planDraftChanges(base: TaskPlan, edited: PlanTask[]) {
  const byId = new Map(base.tasks.map(task => [task.task_id, task]));
  return edited.flatMap(task => {
    const prior = byId.get(task.task_id);
    if (!prior) return [];
    const before = prior.depends_on ?? [];
    const after = task.depends_on ?? [];
    const added = after.filter(id => !before.includes(id));
    const removed = before.filter(id => !after.includes(id));
    const objective = task.objective.trim();
    const changes = {
      ...(added.length || removed.length ? { depends_on: after } : {}),
      ...(objective !== prior.objective ? { objective } : {}),
      ...(task.max_cycles !== prior.max_cycles ? { max_cycles: task.max_cycles } : {}),
    };
    return Object.keys(changes).length ? [{ task, prior, added, removed, changes }] : [];
  });
}

export function taskOverrides(changes: ReturnType<typeof planDraftChanges>) {
  return Object.fromEntries(changes.map(item => [item.task.task_id, item.changes]));
}

export function serializePlanDraft(base: TaskPlan, changes: ReturnType<typeof planDraftChanges>): string {
  return JSON.stringify({
    schema_version: 1,
    plan_id: base.plan_id,
    base_version: base.version,
    base_hash: base.content_hash,
    task_overrides: taskOverrides(changes),
  }, null, 2);
}
