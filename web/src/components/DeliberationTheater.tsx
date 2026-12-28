import {
  ArrowRight,
  Check,
  CheckCircle2,
  Compass,
  Cpu,
  FastForward,
  Flame,
  Pause,
  Play,
  RotateCcw,
  Search,
  SkipForward,
} from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";

import type {
  DeliberationTheaterProjection,
  TheaterCritiqueEdge,
  TheaterUtterance,
} from "../api/types";
import { useI18n } from "../i18n";
import {
  THEATER_ROLES,
  advanceNextUtterance,
  createInitialPlaybackState,
  deriveSeatVisuals,
  deriveVisibleCritiqueEdges,
  indexUtterancesById,
  ingestTheaterUpdate,
  orderedTheaterUtterances,
  restartReplay,
  skipToAllStatic,
  tickPlayback,
  togglePausePlayback,
  type PlaybackState,
  type TheaterRole,
  type TheaterTargetRole,
} from "../lib/deliberationPlayback";
import "../styles/deliberation-theater.css";

export interface DeliberationTheaterProps {
  theater: DeliberationTheaterProjection;
  onOpenRunDetail?: () => void;
}

const SEAT_COORDS: Record<TheaterRole, { x: number; y: number }> = {
  captain: { x: 180, y: 34 },
  researcher: { x: 68, y: 150 },
  logician: { x: 180, y: 162 },
  contrarian: { x: 292, y: 150 },
};

const ROLE_SHORT_MARK: Record<TheaterRole, string> = {
  captain: "队",
  researcher: "研",
  logician: "逻",
  contrarian: "反",
};

const ROLE_COLORS: Record<TheaterRole, { fg: string; bg: string }> = {
  captain: { fg: "var(--role-captain)", bg: "var(--role-captain-soft)" },
  researcher: { fg: "var(--role-researcher)", bg: "var(--role-researcher-soft)" },
  logician: { fg: "var(--role-logician)", bg: "var(--role-logician-soft)" },
  contrarian: { fg: "var(--role-contrarian)", bg: "var(--role-contrarian-soft)" },
};

function RoleGlyph({ role, className }: { role: TheaterRole; className?: string }) {
  switch (role) {
    case "captain":
      return <Compass className={className} aria-hidden="true" />;
    case "researcher":
      return <Search className={className} aria-hidden="true" />;
    case "logician":
      return <Cpu className={className} aria-hidden="true" />;
    case "contrarian":
      return <Flame className={className} aria-hidden="true" />;
  }
}

function roleLabelText(role: TheaterTargetRole, t: (k: string) => string): string {
  switch (role) {
    case "captain":
      return t("总控队长");
    case "researcher":
      return t("事实调研");
    case "logician":
      return t("逻辑推演");
    case "contrarian":
      return t("反共识审视");
    case "all":
      return t("全体成员");
  }
}

function phaseLabelText(phase: DeliberationTheaterProjection["phase"], t: (k: string) => string): string {
  switch (phase) {
    case "assigning":
      return t("阶段 1 · 任务分配");
    case "investigating":
      return t("阶段 2 · 并行调研");
    case "cross_critiquing":
      return t("阶段 3 · 交叉挑刺");
    case "synthesizing":
      return t("阶段 4 · 收敛定稿");
    case "completed":
      return t("讨论已收敛");
    case "failed":
      return t("讨论中断");
    default:
      return t("准备就绪");
  }
}

function utterancePhaseLabel(phase: TheaterUtterance["phase"], t: (k: string) => string): string {
  switch (phase) {
    case "decompose":
      return t("任务派发");
    case "investigate":
      return t("调研发言");
    case "debate":
      return t("交叉挑刺");
    case "synthesize":
      return t("队长收敛");
  }
}

function severityLabel(severity: TheaterCritiqueEdge["severity"], t: (k: string) => string): string {
  switch (severity) {
    case "high":
      return t("高优先挑刺");
    case "medium":
      return t("核实质疑");
    case "low":
      return t("补充完善");
    default:
      return t("共识确认");
  }
}

function bubbleTailForRole(role: TheaterRole): "left" | "center" | "right" {
  if (role === "researcher") return "left";
  if (role === "contrarian") return "right";
  return "center";
}

function buildCurvedEdgePath(from: TheaterRole, to: TheaterTargetRole): string {
  const start = SEAT_COORDS[from];
  const end = to === "all" ? SEAT_COORDS.captain : SEAT_COORDS[to];
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const dist = Math.hypot(dx, dy) || 1;
  // Pull endpoints back slightly so arrows stop cleanly outside the 44px medallion ring.
  const pad = 26;
  const sx = start.x + (dx / dist) * pad;
  const sy = start.y + (dy / dist) * pad;
  const ex = end.x - (dx / dist) * (pad + 4);
  const ey = end.y - (dy / dist) * (pad + 4);
  const mx = (sx + ex) / 2;
  const my = (sy + ey) / 2;
  // Arc gently upward/inward so bidirectional edges between two peers do not overlap.
  const nx = -dy / dist;
  const ny = dx / dist;
  const curve = from === "researcher" && to === "contrarian" ? -34 : 24;
  const cx = mx + nx * curve;
  const cy = my + ny * curve;
  return `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
}

export function DeliberationTheater({
  theater,
  onOpenRunDetail,
}: DeliberationTheaterProps) {
  const { t } = useI18n();
  const svgIdPrefix = useId().replace(/:/g, "");
  const [playback, setPlayback] = useState<PlaybackState>(() =>
    createInitialPlaybackState(theater),
  );
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);

  useEffect(() => {
    setPlayback((prev) => ingestTheaterUpdate(prev, theater));
  }, [theater]);

  const isTimerActive =
    (playback.mode === "live_queue" || playback.mode === "replaying") &&
    playback.activeUtteranceId !== null;

  useEffect(() => {
    if (!isTimerActive) return;
    const stepMs = 100;
    const id = window.setInterval(() => {
      setPlayback((prev) => tickPlayback(prev, stepMs, theater));
    }, stepMs);
    return () => window.clearInterval(id);
  }, [isTimerActive, theater]);

  const orderedUtterances = useMemo(() => orderedTheaterUtterances(theater), [theater]);
  const utterancesById = useMemo(() => indexUtterancesById(theater), [theater]);
  const seatVisuals = useMemo(
    () => deriveSeatVisuals(playback, theater),
    [playback, theater],
  );
  const visibleEdges = useMemo(
    () => deriveVisibleCritiqueEdges(playback, theater),
    [playback, theater],
  );

  const activeUtterance = playback.activeUtteranceId
    ? utterancesById[playback.activeUtteranceId] ?? null
    : null;

  const activeCritiqueEdge = useMemo(() => {
    if (selectedEdgeId) {
      return visibleEdges.find((e) => e.edge.edge_id === selectedEdgeId)?.edge ?? null;
    }
    if (activeUtterance?.critiques?.length) {
      return activeUtterance.critiques[0] ?? null;
    }
    return null;
  }, [activeUtterance, selectedEdgeId, visibleEdges]);

  const progressPct =
    playback.activeDurationMs > 0
      ? Math.max(
          0,
          Math.min(
            100,
            ((playback.activeDurationMs - playback.activeRemainingMs) /
              playback.activeDurationMs) *
              100,
          ),
        )
      : 0;

  const isStaticAll = playback.mode === "completed_static";
  const hasUtterances = orderedUtterances.length > 0;
  const canPauseToggle =
    !isStaticAll &&
    (playback.mode === "paused" ||
      playback.activeUtteranceId !== null ||
      playback.queue.length > 0);
  const canAdvance = !isStaticAll && (playback.activeUtteranceId !== null || playback.queue.length > 0);
  const isAssigningRays =
    theater.phase === "assigning" ||
    activeUtterance?.phase === "decompose" ||
    (theater.is_live && theater.phase === "investigating");

  const queuedUtterances = playback.queue
    .map((id) => utterancesById[id])
    .filter((u): u is TheaterUtterance => Boolean(u));

  const spokenUtterances = playback.spokenIds
    .map((id) => utterancesById[id])
    .filter((u): u is TheaterUtterance => Boolean(u));

  return (
    <section
      className="dtheater"
      data-testid="deliberation-theater"
      data-playback-mode={playback.mode}
      data-phase={theater.phase}
      aria-label={t("多体讨论漫画剧场")}
    >
      {/* ── Top Playback & Status Toolbar ── */}
      <div className="dtheater-toolbar">
        <div className="dtheater-toolbar-meta">
          <span className="dtheater-face-cluster" aria-hidden="true">
            {THEATER_ROLES.map((role) => (
              <span
                key={role}
                className="dtheater-face-dot"
                data-visual={seatVisuals[role].visual}
                style={{
                  color: ROLE_COLORS[role].fg,
                  background: ROLE_COLORS[role].bg,
                }}
              >
                {ROLE_SHORT_MARK[role]}
              </span>
            ))}
          </span>
          <span className="dtheater-phase-badge" data-live={theater.is_live ? "true" : "false"}>
            {phaseLabelText(theater.phase, t)}
          </span>
          <span className="text-[11px] text-muted-foreground tabular-nums">
            R{theater.round_index + 1}/{Math.max(1, theater.total_rounds)}
          </span>
        </div>

        <div className="dtheater-controls" role="toolbar" aria-label={t("剧场播放控制")}>
          {canPauseToggle && (
            <button
              type="button"
              className="dtheater-ctrl-btn"
              data-testid="theater-toggle-pause"
              onClick={() => setPlayback((prev) => togglePausePlayback(prev, theater))}
              title={playback.mode === "paused" ? t("继续播放") : t("暂停播放")}
            >
              {playback.mode === "paused" ? (
                <>
                  <Play className="size-3" />
                  <span>{t("继续")}</span>
                </>
              ) : (
                <>
                  <Pause className="size-3" />
                  <span>{t("暂停")}</span>
                </>
              )}
            </button>
          )}

          {canAdvance && (
            <button
              type="button"
              className="dtheater-ctrl-btn"
              data-testid="theater-next-btn"
              onClick={() => setPlayback((prev) => advanceNextUtterance(prev, theater))}
              title={t("切换到下一句发言")}
            >
              <SkipForward className="size-3" />
              <span>{t("下一句")}</span>
            </button>
          )}

          {!isStaticAll && hasUtterances && (
            <button
              type="button"
              className="dtheater-ctrl-btn"
              data-testid="theater-skip-btn"
              onClick={() => {
                setSelectedEdgeId(null);
                setPlayback((prev) => skipToAllStatic(prev, theater));
              }}
              title={t("跳过动画并展开全部发言与挑刺记录")}
            >
              <FastForward className="size-3" />
              <span>{t("展开全部")}</span>
            </button>
          )}

          {hasUtterances && (
            <button
              type="button"
              className="dtheater-ctrl-btn"
              data-testid="theater-replay-btn"
              data-primary={isStaticAll ? "true" : "false"}
              onClick={() => {
                setSelectedEdgeId(null);
                setPlayback(restartReplay(theater));
              }}
              title={t("按真实完成顺序重播多体讨论剧场")}
            >
              <RotateCcw className="size-3" />
              <span>{t("重播剧场")}</span>
            </button>
          )}
        </div>
      </div>

      {/* ── Stage Arena: Captain Hub + 3 Specialists + SVG Flow Lines ── */}
      <div className="dtheater-arena">
        <div className="dtheater-stage-canvas">
          <svg
            className="dtheater-flow-svg"
            viewBox="0 0 360 222"
            preserveAspectRatio="xMidYMid meet"
            aria-hidden="true"
          >
            <defs>
              <marker
                id={`${svgIdPrefix}-arrow-high`}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--role-contrarian)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-medium`}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--role-captain)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-low`}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--role-logician)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-info`}
                viewBox="0 0 10 10"
                refX="8"
                refY="5"
                markerWidth="5.5"
                markerHeight="5.5"
                orient="auto-start-reverse"
              >
                <path d="M 0 1 L 10 5 L 0 9 z" fill="var(--role-researcher)" />
              </marker>
            </defs>

            {/* Stage 1 Dispatch Rays: Captain -> 3 Specialists */}
            {(["researcher", "logician", "contrarian"] as const).map((target) => (
              <line
                key={`ray-${target}`}
                className="dtheater-dispatch-ray"
                data-active={isAssigningRays ? "true" : "false"}
                x1={SEAT_COORDS.captain.x}
                y1={88}
                x2={SEAT_COORDS[target].x}
                y2={SEAT_COORDS[target].y - 26}
              />
            ))}

            {/* Stage 3 Cross-Critique Directed Arrows (from_agent -> to_agent) */}
            {visibleEdges.map(({ edge, isActive }) => {
              const highlighted =
                isActive || (selectedEdgeId !== null && selectedEdgeId === edge.edge_id);
              const severity = edge.severity ?? "medium";
              return (
                <path
                  key={edge.edge_id}
                  data-testid={`critique-edge-${edge.from_agent}-${edge.to_agent}`}
                  className="dtheater-critique-path"
                  data-severity={severity}
                  data-active={highlighted ? "true" : "false"}
                  d={buildCurvedEdgePath(edge.from_agent, edge.to_agent)}
                  markerEnd={`url(#${svgIdPrefix}-arrow-${severity})`}
                />
              );
            })}
          </svg>

          {THEATER_ROLES.map((role) => {
            const info = seatVisuals[role];
            const isCritiqueSource = activeCritiqueEdge?.from_agent === role;
            const isCritiqueTarget =
              activeCritiqueEdge?.to_agent === role ||
              (activeCritiqueEdge?.to_agent === "all" && role !== activeCritiqueEdge.from_agent);
            const dimmed =
              Boolean(activeCritiqueEdge) && !isCritiqueSource && !isCritiqueTarget && info.visual !== "speaking";

            let pillLabel = t("待命");
            if (info.visual === "speaking") pillLabel = t("发言中");
            else if (info.visual === "queued") {
              pillLabel = t("已就绪 · 排队 #{pos}", { pos: info.queuePosition ?? 1 });
            } else if (info.visual === "thinking") pillLabel = t("思考中…");
            else if (info.visual === "done") pillLabel = t("已完成");
            else if (info.visual === "failed") pillLabel = t("执行失败");

            return (
              <div
                key={role}
                className="dtheater-seat"
                data-testid={`theater-seat-${role}`}
                data-role={role}
                data-visual={info.visual}
                data-dimmed={dimmed ? "true" : "false"}
                data-critique-role={
                  isCritiqueSource ? "source" : isCritiqueTarget ? "target" : undefined
                }
              >
                <div className="dtheater-avatar-ring">
                  <RoleGlyph role={role} className="size-4.5" />
                </div>
                <span className="dtheater-seat-name">{roleLabelText(role, t)}</span>
                <span className="dtheater-seat-pill" data-visual={info.visual}>
                  {info.visual === "done" && <Check className="size-2.5" />}
                  {pillLabel}
                </span>
              </div>
            );
          })}
        </div>
      </div>

      {/* ── Single-Speaker Comic Speech Bubble (Strict Non-Interrupting FIFO Spotlight) ── */}
      {!isStaticAll && activeUtterance && (
        <>
          {activeUtterance.phase === "debate" &&
            activeUtterance.critiques &&
            activeUtterance.critiques.length > 0 && (
              <div className="dtheater-peer-line" data-testid="theater-peer-handoff-line">
                <span className="dtheater-peer-chip">
                  <span>{roleLabelText(activeUtterance.critiques[0]!.from_agent, t)}</span>
                  <ArrowRight className="size-3 text-muted-foreground" />
                  <span>{roleLabelText(activeUtterance.critiques[0]!.to_agent, t)}</span>
                  <span className="text-muted-foreground">· {t("交叉挑刺")}</span>
                </span>
              </div>
            )}

          <div className="dtheater-bubble-wrap">
            <article
              key={activeUtterance.utterance_id}
              className="dtheater-bubble"
              data-testid="theater-active-bubble"
              data-speaker={activeUtterance.agent_role}
              data-tail={bubbleTailForRole(activeUtterance.agent_role)}
            >
            <div className="dtheater-bubble-head">
              <span className="dtheater-speaker-tag">
                <RoleGlyph role={activeUtterance.agent_role} className="size-3.5" />
                <span>{roleLabelText(activeUtterance.agent_role, t)}</span>
              </span>
              <span className="dtheater-phase-tag">
                {utterancePhaseLabel(activeUtterance.phase, t)}
              </span>
            </div>

            <p className="dtheater-bubble-text">{activeUtterance.speech_summary}</p>

            {activeUtterance.key_points && activeUtterance.key_points.length > 0 && (
              <ul className="dtheater-points">
                {activeUtterance.key_points.slice(0, 3).map((pt, idx) => (
                  <li key={`${activeUtterance.utterance_id}-pt-${idx}`}>{pt}</li>
                ))}
              </ul>
            )}

            {activeUtterance.critiques && activeUtterance.critiques.length > 0 && (
              <div className="dtheater-critique-list">
                {activeUtterance.critiques.map((edge) => (
                  <div
                    key={edge.edge_id}
                    className="dtheater-critique-item"
                    data-severity={edge.severity ?? "medium"}
                  >
                    <div className="dtheater-critique-route">
                      <span>
                        {t("向 {target} 指出：", {
                          target: roleLabelText(edge.to_agent, t),
                        })}
                        {edge.topic}
                      </span>
                      {edge.resolved ? (
                        <span className="dtheater-resolved-tag">
                          <CheckCircle2 className="size-3" />
                          {t("已收敛")}
                        </span>
                      ) : (
                        <span className="text-[10px] text-muted-foreground">
                          {severityLabel(edge.severity, t)}
                        </span>
                      )}
                    </div>
                    <p className="m-0 text-muted-foreground">{edge.summary}</p>
                  </div>
                ))}
              </div>
            )}

            <div className="dtheater-progress-track" aria-hidden="true">
              <div
                className="dtheater-progress-fill"
                style={{ width: `${progressPct}%` }}
              />
            </div>
            </article>
          </div>
        </>
      )}

      {/* ── Waiting FIFO Queue Indicator (Proof of Non-Interrupting Discipline) ── */}
      {!isStaticAll && queuedUtterances.length > 0 && (
        <div className="dtheater-queue-strip" data-testid="theater-queue-strip">
          <span>{t("排队待发言（不抢话）：")}</span>
          {queuedUtterances.map((utt, idx) => (
            <span key={utt.utterance_id} className="dtheater-queue-chip">
              #{idx + 1} {roleLabelText(utt.agent_role, t)}
            </span>
          ))}
        </div>
      )}

      {/* ── Empty / Live Thinking Placeholder before First Utterance Arrives ── */}
      {!isStaticAll && !activeUtterance && queuedUtterances.length === 0 && (
        <div className="dtheater-assignment-card">
          <div className="dtheater-section-label">
            <span>{t("多体讨论进行中")}</span>
          </div>
          <p className="m-0 text-muted-foreground">
            {theater.captain_assignment?.problem_framing ??
              t("总控队长正在分解议题并向三位专职专家派发调研任务…")}
          </p>
        </div>
      )}

      {/* ── Captain Task Framing (Visible in Static Mode or when already assigned) ── */}
      {isStaticAll && theater.captain_assignment && (
        <div className="dtheater-assignment-card">
          <div className="dtheater-section-label">
            <span>{t("队长派题与核心张力")}</span>
            <span>{t("Round {n}", { n: theater.round_index + 1 })}</span>
          </div>
          <p className="m-0 text-foreground">{theater.captain_assignment.problem_framing}</p>
          {theater.captain_assignment.key_tensions &&
            theater.captain_assignment.key_tensions.length > 0 && (
              <ul className="dtheater-points">
                {theater.captain_assignment.key_tensions.slice(0, 3).map((tension, idx) => (
                  <li key={`tension-${idx}`}>{tension}</li>
                ))}
              </ul>
            )}
        </div>
      )}

      {/* ── Ordered Transcript & Cross-Critique Edges ── */}
      {(isStaticAll ? orderedUtterances.length > 0 : spokenUtterances.length > 0) && (
        <div className="dtheater-transcript">
          <div className="dtheater-section-label">
            <span>
              {isStaticAll
                ? t("按真实完成顺序发言录（{count} 条）", { count: orderedUtterances.length })
                : t("已发言记录（{count} 条）", { count: spokenUtterances.length })}
            </span>
            {(theater.cross_critique_edges?.length ?? 0) > 0 && (
              <span>
                {t("{count} 条交叉挑刺", { count: theater.cross_critique_edges?.length ?? 0 })}
              </span>
            )}
          </div>

          {(isStaticAll ? orderedUtterances : spokenUtterances).map((utt) => {
            const firstEdgeId = utt.critiques?.[0]?.edge_id ?? null;
            const isSelected = Boolean(firstEdgeId && selectedEdgeId === firstEdgeId);
            return (
              <div
                key={utt.utterance_id}
                className="dtheater-transcript-card"
                data-selected={isSelected ? "true" : "false"}
                onClick={() => {
                  if (firstEdgeId) {
                    setSelectedEdgeId((prev) => (prev === firstEdgeId ? null : firstEdgeId));
                  }
                }}
              >
                <div className="dtheater-bubble-head">
                  <span className="dtheater-speaker-tag">
                    <RoleGlyph role={utt.agent_role} className="size-3.5" />
                    <span>{roleLabelText(utt.agent_role, t)}</span>
                  </span>
                  <span className="dtheater-phase-tag">
                    {utterancePhaseLabel(utt.phase, t)}
                  </span>
                </div>
                <p className="m-0 text-foreground">{utt.speech_summary}</p>
                {utt.critiques && utt.critiques.length > 0 && (
                  <div className="dtheater-critique-list">
                    {utt.critiques.map((edge) => (
                      <div
                        key={edge.edge_id}
                        className="dtheater-critique-item"
                        data-severity={edge.severity ?? "medium"}
                      >
                        <div className="dtheater-critique-route">
                          <span>
                            {roleLabelText(edge.from_agent, t)} → {roleLabelText(edge.to_agent, t)}
                            {" · "}
                            {edge.topic}
                          </span>
                          {edge.resolved && (
                            <span className="dtheater-resolved-tag">
                              <CheckCircle2 className="size-3" />
                              {t("已收敛")}
                            </span>
                          )}
                        </div>
                        <p className="m-0 text-muted-foreground">{edge.summary}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* ── Convergence Summary Footer ── */}
      {isStaticAll && theater.executive_summary && (
        <div className="dtheater-summary-footer">
          <div className="dtheater-section-label">
            <span>{t("队长收敛结论")}</span>
            <span>
              {t("已收敛 {resolved} · 待裁决 {pending}", {
                resolved: theater.resolved_conflict_count ?? 0,
                pending: theater.pending_decision_count ?? 0,
              })}
            </span>
          </div>
          <p className="m-0 text-foreground">{theater.executive_summary}</p>
          {onOpenRunDetail && (
            <div className="mt-2 flex justify-end">
              <button
                type="button"
                className="dtheater-ctrl-btn"
                onClick={onOpenRunDetail}
              >
                <span>{t("查看完整 L2 讨论详情 ↗")}</span>
              </button>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
