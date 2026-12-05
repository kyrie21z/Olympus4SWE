import { useCallback, useMemo, useState } from "react";
import {
  MarkerType, Position, ViewportPortal, type Edge, type EdgeTypes, type NodeHandle, type NodeTypes,
  type OnNodesChange, type XYPosition,
} from "@xyflow/react";

import { GraphCanvas, frameHeight, useMarkerPrefix } from "../canvas/GraphCanvas";
import { useGraphIsland } from "../canvas/useGraphIsland";
import { OrthogonalEdge, edgeTone } from "../edges/OrthogonalEdge";
import type { IslandController } from "../island";
import { edgeLineage, nodeLineage } from "../lineage";
import type { DagGraphProps } from "../types";
import { useT } from "../../i18n";
import {
  NODE_H,
  NODE_W,
  computeDagLayout,
  layeredFallback,
  normalizeGraph,
  topologySignature,
  type DagLayout,
} from "./layout";
import { TaskCard, type TaskCardNode } from "./TaskCard";

const NODE_TYPES: NodeTypes = { task: TaskCard };
const EDGE_TYPES: EdgeTypes = { orthogonal: OrthogonalEdge };

/** Adaptive frame bounds (px). */
const MIN_HEIGHT = 300;
const MAX_HEIGHT = 540;

const handlesFor = (height: number): NodeHandle[] => [
  { type: "target", position: Position.Left, x: 0, y: height / 2, width: 1, height: 1 },
  { type: "source", position: Position.Right, x: NODE_W - 1, y: height / 2, width: 1, height: 1 },
];

export function DagGraph(props: DagGraphProps & { controller: IslandController }) {
  const t = useT();
  const { runId, selectedId, onSelect, onConnect, controller } = props;
  const editable = Boolean(onConnect);
  const markerPrefix = useMarkerPrefix();
  const [positions, setPositions] = useState(new Map<string, XYPosition>());
  const moveNodes: OnNodesChange<TaskCardNode> = useCallback((changes) => {
    const moved = changes.getByType("position").filter(change => change.position);
    if (!moved.length) return;
    setPositions((previous) => {
      const next = new Map(previous);
      for (const change of moved) {
        if (change.position) next.set(change.id, change.position);
      }
      return next;
    });
  }, []);

  const graph = useMemo(() => normalizeGraph(props.nodes, props.edges), [props.nodes, props.edges]);
  const signature = useMemo(
    () => topologySignature(runId, graph.nodes, graph.edges),
    [runId, graph],
  );
  const runLayout = useCallback(
    (snapshot: typeof graph, sig: string): Promise<DagLayout> =>
      computeDagLayout(snapshot.nodes, snapshot.edges, sig),
    [],
  );
  const { current, lineage, select, hover, focus } = useGraphIsland(
    graph,
    signature,
    runLayout,
    onSelect,
  );

  const nodes = useMemo<TaskCardNode[]>(() => {
    if (!current) return [];
    return graph.nodes.map((view) => {
      const height = current.heights.get(view.id) ?? NODE_H;
      return {
        id: view.id,
        type: "task" as const,
        position: positions.get(view.id) || current.positions.get(view.id) || { x: 0, y: 0 },
        width: NODE_W,
        height,
        handles: editable ? undefined : handlesFor(height),
        draggable: editable,
        connectable: editable,
        selectable: false,
        focusable: false,
        data: {
          view,
          height,
          selected: view.id === selectedId,
          editable,
          lineage: nodeLineage(lineage, view.id),
          select,
          hover,
          focus,
        },
      };
    });
  }, [current, graph, lineage, selectedId, select, hover, focus, editable, positions]);

  const edges = useMemo<Edge[]>(() => {
    if (!current) return [];
    return graph.edges.map((edge) => {
      if (editable) return {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        type: "smoothstep",
        markerEnd: { type: MarkerType.ArrowClosed, color: "var(--accent)" },
        style: { stroke: "var(--accent)" },
      };
      const tone = edgeTone(edge);
      const relation = edgeLineage(lineage, edge.source, edge.target);
      return {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        type: "orthogonal" as const,
        selectable: false,
        focusable: false,
        zIndex: relation === "related" ? 2 : tone === "default" ? 0 : 1,
        data: {
          points: current.routes.get(edge.id) || [],
          tone,
          markerId: `${markerPrefix}-${tone}`,
          lineage: relation,
        },
      };
    });
  }, [current, graph, lineage, markerPrefix, editable]);

  const contentHeight = useMemo(() => {
    if (current) return current.height;
    return graph.nodes.length ? layeredFallback(graph.nodes, graph.edges, signature).height : 0;
  }, [current, graph, signature]);

  if (!graph.nodes.length) {
    return (
      <div className="ag-island" data-graph="dag" data-empty="true">
        <p className="ag-notice" role="status">
          {props.emptyMessage || t("当前运行尚未生成任务 DAG")}
        </p>
      </div>
    );
  }

  return (
    <GraphCanvas
      graph="dag"
      layout={current}
      height={frameHeight(contentHeight, MIN_HEIGHT, MAX_HEIGHT)}
      ariaLabel={props.ariaLabel || t("任务依赖有向无环图")}
      nodes={nodes}
      edges={edges}
      nodeTypes={NODE_TYPES}
      edgeTypes={EDGE_TYPES}
      markerPrefix={markerPrefix}
      controller={controller}
      onConnect={onConnect ? ({ source, target }) => onConnect(source, target) : undefined}
      onNodesChange={editable ? moveNodes : undefined}
      minFitZoom={editable ? 0.45 : undefined}
    >
      {current ? (
        <ViewportPortal>
          <div className="ag-waves" aria-hidden="true">
            {current.waves.map((wave) => (
              <div
                key={wave.layer}
                className="ag-wave"
                data-wave={wave.layer}
                style={{ width: NODE_W, transform: `translate(${wave.x}px, 0px)` }}
              >
                Wave {wave.layer}
              </div>
            ))}
          </div>
        </ViewportPortal>
      ) : null}
    </GraphCanvas>
  );
}
