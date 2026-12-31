import React, { memo, useMemo } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  MarkerType,
  BaseEdge,
  EdgeLabelRenderer,
  getStraightPath,
  type NodeProps,
  type EdgeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

const sides: Record<string, Position> = {
  left: Position.Left,
  right: Position.Right,
  top: Position.Top,
  bottom: Position.Bottom,
};
const TopologyNode = memo(({ data }: NodeProps) => {
  const d = data as any;
  return (
    <div
      data-lab-device={d.picked === undefined ? undefined : d.hostname}
      data-picked={d.picked}
      style={{
        opacity: d.matched === false ? 0.36 : 1,
        outline: d.picked ? "3px solid #0066cc" : undefined,
        width: "100%",
        height: "100%",
        boxSizing: "border-box",
        border:
          d.border && d.reference?.kind !== "cloud"
            ? `1px solid ${d.stroke}`
            : "none",
        borderRadius: 6,
        background: d.fill,
        color: "#151515",
        whiteSpace: "pre-wrap",
        overflowWrap: "anywhere",
        display: "flex",
        justifyContent: "center",
        alignItems: d.kind === "group" ? "flex-start" : "center",
        padding: 2,
        fontSize:
          d.labGroup === "outer"
            ? 24
            : d.labGroup === "role"
              ? 19
              : d.picked !== undefined
                ? 17
                : d.kind === "interface"
                  ? 10
                  : 12,
        fontWeight: d.labGroup ? 600 : undefined,
      }}
    >
      {d.reference?.kind === "cloud" && (
        <svg
          aria-hidden="true"
          viewBox="0 0 100 60"
          preserveAspectRatio="none"
          style={{
            position: "absolute",
            inset: 0,
            width: "100%",
            height: "100%",
            pointerEvents: "none",
          }}
        >
          <path
            d="M20 50 C-2 50 0 23 17 22 C12 2 40 -3 48 12 C58 -3 86 4 83 23 C104 20 107 48 87 50 Z"
            fill={d.fill}
            stroke={d.stroke}
          />
        </svg>
      )}
      <span
        style={
          d.reference?.kind === "cloud"
            ? { position: "relative", padding: "8px 15px" }
            : undefined
        }
      >
        {d.picked && <strong aria-hidden="true">✓ </strong>}
        {d.label}
        {d.missingConfig && (
          <strong style={{ display: "block", color: "#9f3a05" }}>
            Config 不足
          </strong>
        )}
      </span>
      {(d.handles || []).map((h: any) => (
        <Handle
          key={h.id}
          id={h.id}
          type={h.type}
          position={sides[h.side]}
          isConnectable={false}
          style={{
            opacity: 0,
            ...(h.side === "left" || h.side === "right"
              ? { top: `${h.anchor.y * 100}%` }
              : { left: `${h.anchor.x * 100}%` }),
          }}
        />
      ))}
    </div>
  );
});
const TopologyEdge = memo((props: EdgeProps) => {
  const [path, x, y] = getStraightPath(props);
  return (
    <>
      <BaseEdge
        id={props.id}
        path={path}
        markerEnd={props.markerEnd}
        style={props.style}
      />
      {props.label && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${x}px,${y}px)`,
              whiteSpace: "pre-wrap",
              fontSize: 10,
              background: "#ffffff",
              color: "#151515",
              pointerEvents: "none",
            }}
          >
            {props.label}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
});
const nodeTypes = { alredTopology: TopologyNode };
const edgeTypes = { alredTopology: TopologyEdge };

/** Read-only shared placement; no device operation, HTML label or external layout service. */
export function TopologyCanvas({
  model,
  onHost,
  onLink,
  onReference,
  onLogical,
}: {
  model: any;
  onHost: (host: string) => void;
  onLink?: (edge: any) => void;
  onReference?: (reference: any) => void;
  onLogical?: (service: string) => void;
}) {
  const { nodes, edges } = useMemo(() => {
    const nodes = model.nodes.map((n: any) => ({
      ...n,
      draggable: false,
      style: { width: n.width, height: n.height },
      data: { ...n.data, handles: [] },
    }));
    const byId = new Map(nodes.map((n: any) => [n.id, n]));
    const edges = model.edges.map((e: any) => {
      for (const end of ["source", "target"]) {
        const node = byId.get(e[end]) as any;
        node?.data.handles.push({
          id: `${e.id}-${end}`,
          type: end,
          side: e[`${end}Handle`],
          anchor: e.data[`${end}_anchor`],
        });
      }
      return {
        ...e,
        type: "alredTopology",
        sourceHandle: `${e.id}-source`,
        targetHandle: `${e.id}-target`,
        style: {
          stroke: e.data.stroke,
          strokeWidth: e.data.width,
          strokeDasharray: e.data.dash_pattern || undefined,
        },
        markerEnd: e.data.directed
          ? { type: MarkerType.ArrowClosed, color: e.data.stroke }
          : undefined,
      };
    });
    return { nodes, edges };
  }, [model]);
  return (
    <section
      aria-label="構成図"
      style={{ height: 560, minWidth: 0, background: "#f8fafc" }}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onlyRenderVisibleElements={nodes.length > 400}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesReconnectable={false}
        onEdgeClick={(_, edge) => onLink?.(edge)}
        onNodeClick={(_, node) => {
          if (node.data.reference) {
            onReference?.(node.data.reference);
            return;
          }
          if (node.data.logical_resource) {
            if (typeof node.data.hostname === "string")
              onLogical?.(node.data.hostname);
            return;
          }
          if (typeof node.data.hostname === "string")
            onHost(node.data.hostname);
        }}
        fitView
        minZoom={0.001}
        maxZoom={3}
      >
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </section>
  );
}
