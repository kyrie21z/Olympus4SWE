import { ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";

import type { DesignSpec, GoalSpec, RunProjection } from "../api/types";
import type { Workbench } from "../state/workbench";
import { RequirementComparison } from "./RequirementComparison";
import { useT } from "../i18n";
import { localized } from "../i18n/localized";
import { formatSchemaFields } from "../lib/designStructure";
import { splitRequirementText } from "../lib/goalSpecGuide";
import { unresolvedAmbiguities } from "../lib/labels";
import { DesignArchitecture } from "./DesignArchitecture";
import { BrowserTemplates } from "./BrowserTemplates";
import { RequirementQuality } from "./RequirementQuality";
import { Badge, Card, DataTable, KeyValues, Mono, Notice, Row } from "./ui";

export function DesignTradeoff({ choice, cost }: { choice: string; cost: string }) {
  const t = useT();
  return (
    <>
      <span>{t("选择：{choice}", { choice })}</span>
      <br />
      <span>{t("代价：{cost}", { cost })}</span>
    </>
  );
}

export function DesignStructure({ design }: { design: DesignSpec }) {
  const t = useT();
  const contracts = design.interfaces || [];
  return (
    <>
      <DataTable
        label={t("模块图")}
        caption={t("模块图 · 模块边界与独占写入路径")}
        columns={[
          t("模块"),
          t("名称"),
          t("职责"),
          t("关联需求"),
          t("目标路径"),
          t("依赖模块"),
        ]}
        rows={(design.modules || []).map((module) => {
          const providers = new Set(
            contracts
              .filter((iface) => (iface.consumer_module_ids || []).includes(module.id))
              .map((iface) => iface.provider_module_id),
          );
          return {
            key: module.id,
            cells: [
              <Mono>{module.id}</Mono>,
              module.name,
              module.responsibility,
              <Mono>{(module.requirement_refs || []).join(", ")}</Mono>,
              <Mono>{(module.target_paths || []).join(", ")}</Mono>,
              <Mono>{[...providers].join(", ") || "—"}</Mono>,
            ],
          };
        })}
      />
      <Card title={t("数据模型")}>
        <ul className="spec-list">
          {(design.data_models || []).length ? (
            (design.data_models || []).map((entity) => (
              <li key={entity.name}>
                <strong>{entity.name}</strong>{" "}
                <span className="card-note">
                  {t("owner {module}", { module: entity.owner_module_id })}
                </span>
                <br />
                <span className="mono">{(entity.fields || []).join(", ")}</span>
                {entity.notes ? (
                  <>
                    {" "}
                    <span className="card-note">{entity.notes}</span>
                  </>
                ) : null}
              </li>
            ))
          ) : (
            <li>{t("（无）")}</li>
          )}
        </ul>
      </Card>
      <Card title={t("接口契约")}>
        <ul className="spec-list">
          {contracts.length ? (
            contracts.map((iface) => {
              const inText = formatSchemaFields(iface.input_schema);
              const outText = formatSchemaFields(iface.output_schema);
              const refsText = (iface.data_entity_refs || []).join(", ");
              const errors = iface.error_cases || [];
              return (
                <li key={iface.id}>
                  <strong className="mono">{iface.id}</strong> <Badge>{iface.protocol || "http_or_fn"}</Badge>{" "}
                  <span className="mono">{iface.signature}</span>
                  <br />
                  <span className="card-note">
                    {iface.provider_module_id} → {(iface.consumer_module_ids || []).join(", ") || "external"}
                  </span>
                  {inText ? (
                    <>
                      <br />
                      <span className="card-note">
                        {t("入参：")}
                        <span className="mono">{inText}</span>
                      </span>
                    </>
                  ) : null}
                  {outText ? (
                    <>
                      <br />
                      <span className="card-note">
                        {t("出参：")}
                        <span className="mono">{outText}</span>
                      </span>
                    </>
                  ) : null}
                  {refsText ? (
                    <>
                      <br />
                      <span className="card-note">
                        {t("实体：")}
                        <span className="mono">{refsText}</span>
                      </span>
                    </>
                  ) : null}
                  {errors.length ? (
                    <>
                      <br />
                      <span className="card-note">
                        {t("错误：{errors}", { errors: errors.join(t("；")) })}
                      </span>
                    </>
                  ) : null}
                </li>
              );
            })
          ) : (
            <li>{t("（无）")}</li>
          )}
        </ul>
      </Card>
    </>
  );
}

function RequirementCardItem({ req }: { req: GoalSpec["requirements"][number] }) {
  const t = useT();
  const { title, detail } = splitRequirementText(req.description || "");
  const ears = req.ears_criteria || [];
  const criteria = req.acceptance_criteria || [];
  const lines = ears.length
    ? ears.map((criterion) =>
        criterion.condition ? `${criterion.condition} → ${criterion.outcome}` : criterion.outcome,
      )
    : criteria;
  const collapsible = lines.length > 1;
  const [expanded, setExpanded] = useState(false);

  return (
    <article className="goalspec-req-card spec-requirement" data-req-id={req.id}>
      <div className="goalspec-req-head spec-requirement-head">
        <div className="goalspec-req-heading">
          <Badge>{req.id}</Badge>
          {title ? <strong className="goalspec-req-title">{title}</strong> : null}
        </div>
      </div>
      {detail ? <p className="goalspec-req-desc">{detail}</p> : null}
      {lines.length ? (
        <div className="goalspec-criteria-box" data-expanded={expanded || !collapsible ? "true" : "false"}>
          {collapsible && !expanded ? (
            <div className="goalspec-criteria-preview">
              <span className="goalspec-criteria-count">
                {t("{count} 条验收", { count: lines.length })}
              </span>
              <span className="goalspec-criteria-snippet">{lines[0]}</span>
              <button
                type="button"
                className="goalspec-criteria-toggle"
                aria-expanded="false"
                onClick={() => setExpanded(true)}
              >
                <span>{t("展开全部")}</span>
                <ChevronDown size={14} aria-hidden="true" />
              </button>
            </div>
          ) : (
            <>
              {collapsible ? (
                <div className="goalspec-criteria-bar">
                  <span className="goalspec-criteria-count">
                    {t("{count} 条验收", { count: lines.length })}
                  </span>
                  <button
                    type="button"
                    className="goalspec-criteria-toggle"
                    aria-expanded="true"
                    onClick={() => setExpanded(false)}
                  >
                    <span>{t("收起验收")}</span>
                    <ChevronUp size={14} aria-hidden="true" />
                  </button>
                </div>
              ) : null}
              <ul className="goalspec-criteria-list spec-list">
                {lines.map((line, index) => (
                  <li className="goalspec-criterion-row" key={index}>
                    <span className="goalspec-criterion-index">{`${index + 1}.`}</span>
                    <span className="goalspec-criterion-text">{line}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      ) : (
        <p className="goalspec-empty-note">{t("（未声明验收标准）")}</p>
      )}
    </article>
  );
}

function RequirementList({ spec }: { spec: GoalSpec }) {
  return (
    <>
      {(spec.requirements || []).map((req) => (
        <RequirementCardItem req={req} key={req.id} />
      ))}
    </>
  );
}

function ListOrNone({ items, twoColumn = false }: { items: string[] | undefined; twoColumn?: boolean }) {
  const t = useT();
  if (!(items || []).length) {
    return <p className="goalspec-empty-note">{t("（无）")}</p>;
  }
  return (
    <ul className={twoColumn ? "goalspec-oos-grid" : "spec-list"}>
      {(items || []).map((item, index) => (
        <li key={index} className={twoColumn ? "goalspec-oos-item" : undefined}>
          {twoColumn ? <span className="goalspec-oos-dash" aria-hidden="true">—</span> : null}
          <span className={twoColumn ? "goalspec-oos-text" : undefined}>{item}</span>
        </li>
      ))}
    </ul>
  );
}

export function GoalSpecCard({ spec, projection, workbench }: {
  spec: GoalSpec; projection: RunProjection; workbench: Workbench;
}) {
  const t = useT();
  const blockers = unresolvedAmbiguities(projection.spec);
  return (
    <Card
      title={t("GoalSpec · 需求冻结")}
      note={`v${spec.version || 1} · ${String(spec.content_hash || "").slice(0, 12)}`}
      id="run-spec-detail"
    >
      <div className="goalspec-editorial-inner goalspec-readonly-card">
        <section className="goalspec-section goalspec-hero">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">{t("核心目标")}</span>
            <Badge variant={projection.spec_approved ? "ok" : "warn"}>{spec.status || "draft"}</Badge>
          </div>
          <p className="goalspec-goal-lead">{spec.goal}</p>
          <div className="goalspec-meta-row">
            {spec.deliverable_kind ? (
              <span className="goalspec-meta-chip">{`${t("交付形态")} · ${spec.deliverable_kind}`}</span>
            ) : null}
            {(spec.actors || []).length ? (
              <span className="goalspec-meta-chip">{`${t("参与者")} · ${(spec.actors || []).join(", ")}`}</span>
            ) : null}
            {(spec.observable_surfaces || []).length ? (
              <span className="goalspec-meta-chip">{`${t("可观察面")} · ${(spec.observable_surfaces || []).join(", ")}`}</span>
            ) : null}
          </div>
        </section>

        {blockers.length ? (
          <Notice level="warn">
            {t("仍有 {count} 个阻断歧义未回答，批准前需澄清或显式接受风险。", {
              count: blockers.length,
            })}
          </Notice>
        ) : null}

        {!projection.approval_reviews?.approve_spec && (
          <div className="goalspec-tools-strip">
            <RequirementComparison key={`${projection.run_id}:${spec.content_hash}`} run={projection} spec={spec} workbench={workbench} />
            <RequirementQuality key={`quality:${projection.run_id}:${spec.content_hash}`} spec={spec} />
          </div>
        )}

        <BrowserTemplates
          key={`${projection.run_id}:${spec.version}:${spec.content_hash}:${projection.spec_approved}`}
          spec={spec} approved={Boolean(projection.spec_approved)}
        />

        <section className="goalspec-section">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">
              {t("需求与验收 ({count})", { count: (spec.requirements || []).length })}
            </span>
          </div>
          <div className="goalspec-req-list spec-requirements">
            <RequirementList spec={spec} />
          </div>
        </section>

        <section className="goalspec-section goalspec-oos">
          <div className="goalspec-section-head">
            <span className="goalspec-kicker">{t("范围外")}</span>
          </div>
          <ListOrNone items={spec.out_of_scope} twoColumn />
        </section>

        {(spec.constraints || []).length ? (
          <section className="goalspec-section">
            <div className="goalspec-section-head">
              <span className="goalspec-kicker">{t("约束")}</span>
            </div>
            <ListOrNone items={spec.constraints} />
          </section>
        ) : null}
      </div>
    </Card>
  );
}

const IMPACTS: Record<string, string> = localized({
  existing_system: "现有系统",
  deployment: "部署",
  rollback: "回滚",
});

export function DesignSpecCard({ design, projection, active, onTask, initialModuleId }: {
  design: DesignSpec; projection: RunProjection; active: boolean; onTask: (id: string) => void;
  initialModuleId?: string;
}) {
  const t = useT();
  const invariants = design.shared_invariants || [];
  const tradeoffs = design.design_tradeoffs || [];
  const risks = design.risks_and_tradeoffs || [];
  const strategy = design.execution_strategy;
  const strategyBadge =
    strategy === "contract_first_parallel" ? (
      <Badge variant="ok">{t("契约先行并发")}</Badge>
    ) : strategy === "serial_handoff" ? (
      <Badge variant="warn">{t("串行顺序接力")}</Badge>
    ) : null;
  const contractPaths = (design.shared_contract_paths || []).join(", ");
  return (
    <Card
      title={t("DesignSpec · 白盒设计")}
      note={t("{count} 个模块", { count: (design.modules || []).length })}
      id="run-design-detail"
    >
      <DesignArchitecture key={JSON.stringify([projection.run_id, design.content_hash, initialModuleId])}
        design={design} projection={projection} active={active} table={<DesignStructure design={design} />}
        onTask={onTask} initialModuleId={initialModuleId} />
      <KeyValues>
        <Row label={t("架构摘要")}>
          {design.architecture_summary}{" "}
          <Badge variant={projection.design_approved ? "ok" : "warn"}>{design.status || "draft"}</Badge>
        </Row>
        {strategyBadge ? (
          <Row label={t("执行策略")}>
            {strategyBadge}
            {design.strategy_rationale ? (
              <>
                {" "}
                <span className="card-note">{design.strategy_rationale}</span>
              </>
            ) : null}
          </Row>
        ) : null}
        {contractPaths ? (
          <Row label={t("共享契约域")} mono>
            {contractPaths} <Badge>{t("W0 写 · W1 只读")}</Badge>
          </Row>
        ) : null}
        <Row label={t("绑定需求")} mono>
          {design.spec_id || t("（未绑定）")}
        </Row>
        <Row label={t("指纹")} mono>
          {`${String(design.content_hash || "").slice(0, 16)}… · v${design.version || 1}`}
        </Row>
      </KeyValues>
      {invariants.length ? (
        <DataTable
          caption={t("全局不变量（防跨模块隐性漂移）")}
          columns={[t("编号"), t("类别"), t("全局规则"), t("适用范围 / 提示")]}
          rows={invariants.map((inv) => ({
            key: inv.id,
            cells: [
              <Mono>{inv.id}</Mono>,
              <Badge>{inv.category || "rule"}</Badge>,
              inv.rule,
              <>
                {(inv.applies_to || []).join(", ") || t("全局")}
                {inv.enforcement_hint ? (
                  <>
                    {" · "}
                    <span className="card-note">{inv.enforcement_hint}</span>
                  </>
                ) : null}
              </>,
            ],
          }))}
        />
      ) : (
        <Card title={t("全局不变量")}>
          <p className="view-note">
            {t("v1 规格未声明结构化全局不变量（DesignSpec v2 新建架构将强制校验）。")}
          </p>
        </Card>
      )}
      <Card title={t("风险与取舍")}>
        <ul className="spec-list">
          {tradeoffs.length || risks.length ? (
            <>
              {tradeoffs.map(({ impact, choice, cost }, index) => (
                <li key={`t${index}`}>
                  <strong>{IMPACTS[impact]}</strong>
                  <br />
                  <DesignTradeoff choice={choice} cost={cost} />
                </li>
              ))}
              {risks.map((risk, index) => (
                <li key={`r${index}`}>{risk}</li>
              ))}
            </>
          ) : (
            <li>{t("（无）")}</li>
          )}
        </ul>
      </Card>
    </Card>
  );
}
