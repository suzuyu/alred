import React from "react";
import {
  ReactFlow,
  Background,
  Controls,
  Handle,
  Position,
  type NodeProps,
  type ReactFlowProps,
} from "@xyflow/react";
import "./lab-composition.css";
function SwitchNode({ data }: NodeProps) {
  return (
    <>
      <Handle type="target" position={Position.Top} />
      <Handle type="source" position={Position.Bottom} />
      <Handle type="target" position={Position.Left} id="left" />
      <Handle type="source" position={Position.Right} id="right" />
      {data.label as React.ReactNode}
    </>
  );
}
function ClusterFrame({ data }: NodeProps) {
  return <strong>{data.label as string}</strong>;
}
const nodeTypes = { networkSwitch: SwitchNode, clusterFrame: ClusterFrame };

export function LabCompositionCanvas(props: ReactFlowProps) {
  return (
    <ReactFlow
      nodeTypes={nodeTypes}
      fitView
      minZoom={0.03}
      maxZoom={1.15}
      nodesConnectable={false}
      deleteKeyCode={null}
      {...props}
    >
      <Background />
      <Controls showInteractive={false} />
    </ReactFlow>
  );
}
