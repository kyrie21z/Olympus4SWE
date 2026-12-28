import {
  ArrowRight,
  Check,
  CheckCircle2,
  FastForward,
  Pause,
  Play,
  RotateCcw,
  SkipForward,
} from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";

import type {
  DeliberationTheaterProjection,
  TheaterCritiqueEdge,
  TheaterUtterance,
} from "../api/types";
import captainAvatar from "../assets/council/captain.png";
import criticAvatar from "../assets/council/critic.png";
import logicianAvatar from "../assets/council/logician.png";
import researcherAvatar from "../assets/council/researcher.png";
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
  resolveCritiqueTargets,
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

interface CouncilSeatMeta {
  name: string;
  subtitleKey: string;
  avatar: string;
  coord: { x: number; y: number };
  tail: "left" | "center" | "right";
}

const COUNCIL_STAGE_CENTER = { x: 180, y: 124 };

const COUNCIL_SEATS: Record<TheaterRole, CouncilSeatMeta> = {
  captain: {
    name: "Captain",
    subtitleKey: "主持收口",
    avatar: captainAvatar,
    coord: { x: 180, y: 36 },
    tail: "center",
  },
  researcher: {
    name: "Researcher",
    subtitleKey: "梳理场景",
    avatar: researcherAvatar,
    coord: { x: 64, y: 164 },
    tail: "left",
  },
  logician: {
    name: "Logician",
    subtitleKey: "核查边界",
    avatar: logicianAvatar,
    coord: { x: 180, y: 178 },
    tail: "center",
  },
  contrarian: {
    name: "Critic",
    subtitleKey: "反方挑刺",
    avatar: criticAvatar,
    coord: { x: 296, y: 164 },
    tail: "right",
  },
};

function roleDisplayName(role: TheaterTargetRole, t: (k: string) => string): string {
  if (role === "all") return t("全体席位");
  return COUNCIL_SEATS[role].name;
}

function roleSubtitle(role: TheaterRole, t: (k: string) => string): string {
  return t(COUNCIL_SEATS[role].subtitleKey);
}

function roleFullLabel(role: TheaterTargetRole, t: (k: string) => string): string {
  if (role === "all") return t("全体席位");
  return `${COUNCIL_SEATS[role].name} · ${t(COUNCIL_SEATS[role].subtitleKey)}`;
}

function phaseLabelText(phase: DeliberationTheaterProjection["phase"], t: (k: string) => string): string {
  switch (phase) {
    case "assigning":
      return t("阶段 1 · 议题派发");
    case "investigating":
      return t("阶段 2 · 并行研判");
    case "cross_critiquing":
      return t("阶段 3 · 交叉挑刺");
    case "synthesizing":
      return t("阶段 4 · 主持收口");
    case "completed":
      return t("议事已收敛");
    case "failed":
      return t("议事中断");
    default:
      return t("议事就绪");
  }
}

function utterancePhaseLabel(phase: TheaterUtterance["phase"], t: (k: string) => string): string {
  switch (phase) {
    case "decompose":
      return t("议题派发");
    case "investigate":
      return t("场景研判");
    case "debate":
      return t("交叉挑刺");
    case "synthesize":
      return t("主持收口");
  }
}

function severityLabel(severity: TheaterCritiqueEdge["severity"], t: (k: string) => string): string {
  switch (severity) {
    case "high":
      return t("反方挑刺");
    case "medium":
      return t("核实质疑");
    case "low":
      return t("补充边界");
    default:
      return t("共识确认");
  }
}

function targetStanceLabel(severity: TheaterCritiqueEdge["severity"], t: (k: string) => string): string {
  switch (severity) {
    case "high":
    case "medium":
      return t("被质询");
    case "low":
      return t("补充边界");
    default:
      return t("回应共识");
  }
}

function sourceStanceLabel(severity: TheaterCritiqueEdge["severity"], t: (k: string) => string): string {
  switch (severity) {
    case "high":
      return t("反方挑刺");
    case "medium":
      return t("交叉质询");
    case "low":
      return t("补充边界");
    default:
      return t("共识确认");
  }
}

function buildCurvedEdgePath(from: TheaterRole, targetRole: TheaterRole): string {
  if (from === targetRole) return "";
  const start = COUNCIL_SEATS[from].coord;
  const end = COUNCIL_SEATS[targetRole].coord;
  const dx = end.x - start.x;
  const dy = end.y - start.y;
  const dist = Math.hypot(dx, dy) || 1;
  // Pull endpoints cleanly outside the 52-54px circular medallion double-ring.
  const startPad = 31;
  const endPad = 35;
  const sx = start.x + (dx / dist) * startPad;
  const sy = start.y + (dy / dist) * startPad;
  const ex = end.x - (dx / dist) * endPad;
  const ey = end.y - (dy / dist) * endPad;
  const mx = (sx + ex) / 2;
  const my = (sy + ey) / 2;

  // Bow every arc inward toward the open council-table center so arrows never
  // cross over faces or nameplates, offsetting reverse directions cleanly.
  const reverseBias = from > targetRole ? 10 : -4;
  if (Math.abs(dx) < 8) {
    const bowX = from === "captain" ? 36 : -36;
    return `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${(mx + bowX).toFixed(1)} ${my.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
  }

  const tx = COUNCIL_STAGE_CENTER.x - mx;
  const ty = COUNCIL_STAGE_CENTER.y - my;
  const tDist = Math.hypot(tx, ty) || 1;
  const pull = Math.min(56, Math.max(26, dist * 0.25)) + reverseBias;
  const cx = mx + (tx / tDist) * pull;
  const cy = my + (ty / tDist) * pull;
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
  const canAdvance =
    !isStaticAll && (playback.activeUtteranceId !== null || playback.queue.length > 0);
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

  const hasActiveSpeaker = !isStaticAll && activeUtterance !== null;

  return (
    <section
      className="dtheater"
      data-testid="deliberation-theater"
      data-playback-mode={playback.mode}
      data-phase={theater.phase}
      aria-label={t("Olympus Council · 议事席")}
    >
      {/* ── Top Playback & Status Toolbar ── */}
      <div className="dtheater-toolbar">
        <div className="dtheater-toolbar-meta">
          <span className="dtheater-face-cluster" aria-hidden="true">
            {THEATER_ROLES.map((role) => (
              <span
                key={role}
                className="dtheater-face-dot"
                data-role={role}
                data-visual={seatVisuals[role].visual}
              >
                <img
                  src={COUNCIL_SEATS[role].avatar}
                  alt=""
                  className="dtheater-face-dot-img"
                  decoding="async"
                />
              </span>
            ))}
          </span>
          <span className="dtheater-phase-badge" data-live={theater.is_live ? "true" : "false"}>
            {phaseLabelText(theater.phase, t)}
          </span>
          <span className="dtheater-round-tag">
            R{theater.round_index + 1}/{Math.max(1, theater.total_rounds)}
          </span>
        </div>

        <div className="dtheater-controls" role="toolbar" aria-label={t("议事席播放控制")}>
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
              title={t("按真实完成顺序重播议事过程")}
            >
              <RotateCcw className="size-3" />
              <span>{t("重播议事")}</span>
            </button>
          )}
        </div>
      </div>

      {/* ── Round-Table Council Arena: Captain Presiding + Lower Trio Arc + SVG Flow ── */}
      <div className="dtheater-arena">
        <div className="dtheater-stage-canvas">
          <svg
            className="dtheater-flow-svg"
            viewBox="0 0 360 258"
            preserveAspectRatio="xMidYMid meet"
            aria-hidden="true"
          >
            <defs>
              <marker
                id={`${svgIdPrefix}-arrow-high`}
                viewBox="0 0 10 10"
                refX="8.5"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1.2 L 9.5 5 L 0 8.8 L 2.2 5 z" fill="var(--role-contrarian)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-medium`}
                viewBox="0 0 10 10"
                refX="8.5"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1.2 L 9.5 5 L 0 8.8 L 2.2 5 z" fill="var(--role-captain)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-low`}
                viewBox="0 0 10 10"
                refX="8.5"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1.2 L 9.5 5 L 0 8.8 L 2.2 5 z" fill="var(--role-logician)" />
              </marker>
              <marker
                id={`${svgIdPrefix}-arrow-info`}
                viewBox="0 0 10 10"
                refX="8.5"
                refY="5"
                markerWidth="6"
                markerHeight="6"
                orient="auto-start-reverse"
              >
                <path d="M 0 1.2 L 9.5 5 L 0 8.8 L 2.2 5 z" fill="var(--role-researcher)" />
              </marker>
            </defs>

            {/* Classical Dashed Council Round Table Arc */}
            <ellipse
              className="dtheater-council-table-outer"
              cx={COUNCIL_STAGE_CENTER.x}
              cy={COUNCIL_STAGE_CENTER.y}
              rx={122}
              ry={68}
            />
            <ellipse
              className="dtheater-council-table-inner"
              cx={COUNCIL_STAGE_CENTER.x}
              cy={COUNCIL_STAGE_CENTER.y}
              rx={78}
              ry={40}
            />

            {/* Stage 1 Dispatch Rays: Captain -> 3 Specialists */}
            {(["researcher", "logician", "contrarian"] as const).map((target) => {
              const targetCoord = COUNCIL_SEATS[target].coord;
              return (
                <line
                  key={`ray-${target}`}
                  className="dtheater-dispatch-ray"
                  data-active={isAssigningRays ? "true" : "false"}
                  x1={COUNCIL_SEATS.captain.coord.x}
                  y1={110}
                  x2={targetCoord.x}
                  y2={targetCoord.y - 31}
                />
              );
            })}

            {/* Stage 3 Cross-Critique Flowing Arcs + Luminous Pulse (from_agent -> to_agent) */}
            {visibleEdges.map(({ edge, isActive }) => {
              const highlighted =
                isActive || (selectedEdgeId !== null && selectedEdgeId === edge.edge_id);
              const severity = edge.severity ?? "medium";
              const targets = resolveCritiqueTargets(edge.from_agent, edge.to_agent);
              if (targets.length === 0) return null;
              const isBroadcast = edge.to_agent === "all";
              return (
                <g
                  key={edge.edge_id}
                  data-testid={isBroadcast ? `critique-edge-${edge.from_agent}-all` : undefined}
                >
                  {targets.map((targetRole) => {
                    const d = buildCurvedEdgePath(edge.from_agent, targetRole);
                    if (!d) return null;
                    return (
                      <g key={`${edge.edge_id}-${targetRole}`}>
                        <path
                          data-testid={
                            isBroadcast
                              ? `critique-edge-${edge.from_agent}-all-${targetRole}`
                              : `critique-edge-${edge.from_agent}-${targetRole}`
                          }
                          className="dtheater-critique-path"
                          data-severity={severity}
                          data-active={highlighted ? "true" : "false"}
                          d={d}
                          markerEnd={`url(#${svgIdPrefix}-arrow-${severity})`}
                        />
                        {highlighted && (
                          <path
                            className="dtheater-critique-pulse"
                            data-severity={severity}
                            d={d}
                          />
                        )}
                      </g>
                    );
                  })}
                </g>
              );
            })}
          </svg>

          {THEATER_ROLES.map((role) => {
            const seat = COUNCIL_SEATS[role];
            const info = seatVisuals[role];
            const isCritiqueSource = activeCritiqueEdge?.from_agent === role;
            const isCritiqueTarget =
              activeCritiqueEdge?.to_agent === role ||
              (activeCritiqueEdge?.to_agent === "all" && role !== activeCritiqueEdge.from_agent);
            const critiqueDimmed =
              Boolean(activeCritiqueEdge) &&
              !isCritiqueSource &&
              !isCritiqueTarget &&
              info.visual !== "speaking";
            const listenerDimmed =
              hasActiveSpeaker &&
              !activeCritiqueEdge &&
              info.visual !== "speaking";

            let pillLabel = t("待命");
            if (info.visual === "speaking") pillLabel = t("发言中");
            else if (info.visual === "queued") {
              pillLabel = t("待发言 · #{pos}", { pos: info.queuePosition ?? 1 });
            } else if (info.visual === "thinking") pillLabel = t("思考中…");
            else if (info.visual === "done") pillLabel = t("已发言");
            else if (info.visual === "failed") pillLabel = t("执行失败");

            const showTargetCallout = Boolean(activeCritiqueEdge && isCritiqueTarget);
            const showSourceCallout = Boolean(
              activeCritiqueEdge && isCritiqueSource && info.visual === "speaking",
            );
            const showQueuedBadge = !showTargetCallout && !showSourceCallout && info.visual === "queued";
            const showThinkingDots =
              !showTargetCallout &&
              !showSourceCallout &&
              !critiqueDimmed &&
              info.visual === "thinking";

            return (
              <div
                key={role}
                role="group"
                className="dtheater-seat"
                data-testid={`theater-seat-${role}`}
                data-role={role}
                data-visual={info.visual}
                data-dimmed={critiqueDimmed ? "true" : "false"}
                data-listener-dim={listenerDimmed ? "true" : "false"}
                data-critique-role={
                  isCritiqueSource ? "source" : isCritiqueTarget ? "target" : undefined
                }
                aria-label={`${roleFullLabel(role, t)} (${pillLabel})`}
              >
                <div className="dtheater-avatar-stage">
                  <div className="dtheater-avatar-ring">
                    <img
                      src={seat.avatar}
                      alt={roleFullLabel(role, t)}
                      className="dtheater-avatar-img"
                      data-testid={`theater-avatar-${role}`}
                      decoding="async"
                    />
                  </div>

                  {showTargetCallout && activeCritiqueEdge && (
                    <span
                      className="dtheater-seat-callout"
                      data-tone="target"
                      data-severity={activeCritiqueEdge.severity ?? "medium"}
                      data-testid={`theater-seat-callout-${role}`}
                    >
                      {targetStanceLabel(activeCritiqueEdge.severity, t)}
                    </span>
                  )}

                  {showSourceCallout && activeCritiqueEdge && (
                    <span
                      className="dtheater-seat-callout"
                      data-tone="source"
                      data-severity={activeCritiqueEdge.severity ?? "medium"}
                      data-testid={`theater-seat-callout-${role}`}
                    >
                      {sourceStanceLabel(activeCritiqueEdge.severity, t)}
                    </span>
                  )}

                  {showQueuedBadge && (
                    <span
                      className="dtheater-seat-callout"
                      data-tone="queued"
                      data-testid={`theater-seat-queued-badge-${role}`}
                    >
                      {t("待发言")}
                    </span>
                  )}

                  {showThinkingDots && (
                    <span
                      className="dtheater-thought-bubble"
                      data-testid={`theater-seat-thinking-dots-${role}`}
                      aria-hidden="true"
                    >
                      <span className="dtheater-thought-dot" />
                      <span className="dtheater-thought-dot" />
                      <span className="dtheater-thought-dot" />
                    </span>
                  )}
                </div>

                <div className="dtheater-seat-plate">
                  <span className="dtheater-seat-name">{seat.name}</span>
                  <span className="dtheater-seat-subtitle">{roleSubtitle(role, t)}</span>
                </div>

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
                <span
                  className="dtheater-peer-chip"
                  data-severity={activeUtterance.critiques[0]!.severity ?? "medium"}
                >
                  <span className="dtheater-peer-name">
                    {roleDisplayName(activeUtterance.critiques[0]!.from_agent, t)}
                  </span>
                  <ArrowRight className="size-3 text-muted-foreground" />
                  <span className="dtheater-peer-name">
                    {roleDisplayName(activeUtterance.critiques[0]!.to_agent, t)}
                  </span>
                  <span className="text-muted-foreground">
                    · {severityLabel(activeUtterance.critiques[0]!.severity, t)}
                  </span>
                </span>
              </div>
            )}

          <div className="dtheater-bubble-wrap">
            <article
              key={activeUtterance.utterance_id}
              className="dtheater-bubble"
              data-testid="theater-active-bubble"
              data-speaker={activeUtterance.agent_role}
              data-tail={COUNCIL_SEATS[activeUtterance.agent_role].tail}
            >
              <div className="dtheater-bubble-head">
                <span className="dtheater-speaker-tag">
                  <img
                    src={COUNCIL_SEATS[activeUtterance.agent_role].avatar}
                    alt=""
                    className="dtheater-speaker-mini-avatar"
                    decoding="async"
                  />
                  <span className="dtheater-speaker-name">
                    {roleDisplayName(activeUtterance.agent_role, t)}
                  </span>
                  <span className="dtheater-speaker-sub">
                    · {roleSubtitle(activeUtterance.agent_role, t)}
                  </span>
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
                          {roleDisplayName(edge.from_agent, t)} → {roleDisplayName(edge.to_agent, t)}
                          {" · "}
                          {edge.topic}
                        </span>
                        {edge.resolved ? (
                          <span className="dtheater-resolved-tag">
                            <CheckCircle2 className="size-3" />
                            {t("已收敛")}
                          </span>
                        ) : (
                          <span className="dtheater-severity-tag">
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
            <span
              key={utt.utterance_id}
              className="dtheater-queue-chip"
              data-role={utt.agent_role}
            >
              #{idx + 1} {roleDisplayName(utt.agent_role, t)}
            </span>
          ))}
        </div>
      )}

      {/* ── Empty / Live Thinking Placeholder before First Utterance Arrives ── */}
      {!isStaticAll && !activeUtterance && queuedUtterances.length === 0 && (
        <div className="dtheater-assignment-card">
          <div className="dtheater-section-label">
            <span>{t("Olympus Council 议事进行中")}</span>
          </div>
          <p className="m-0 text-muted-foreground">
            {theater.captain_assignment?.problem_framing ??
              t("Captain 正在拆解议题并向三位席位派发调研任务…")}
          </p>
        </div>
      )}

      {/* ── Captain Task Framing (Visible in Static Mode or when already assigned) ── */}
      {isStaticAll && theater.captain_assignment && (
        <div className="dtheater-assignment-card">
          <div className="dtheater-section-label">
            <span>{t("Captain 派题与核心张力")}</span>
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
                    <img
                      src={COUNCIL_SEATS[utt.agent_role].avatar}
                      alt=""
                      className="dtheater-speaker-mini-avatar"
                      decoding="async"
                    />
                    <span className="dtheater-speaker-name">
                      {roleDisplayName(utt.agent_role, t)}
                    </span>
                    <span className="dtheater-speaker-sub">
                      · {roleSubtitle(utt.agent_role, t)}
                    </span>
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
                            {roleDisplayName(edge.from_agent, t)} → {roleDisplayName(edge.to_agent, t)}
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
            <span>{t("Captain 主持收口结论")}</span>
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
