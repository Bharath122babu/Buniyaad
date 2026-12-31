// The plan boards: a whiteboard on each pod room's north wall and one on legs beside the front desk
// (the Planner's). Each draws its run's task tree as laid out by state/board.ts: a box per task,
// coloured by its state, a line to its parent, the pod's own tasks outlined in the pod's colour.
import { memo } from "react";

import type { BoardView } from "../state/board";
import { STATE_COLORS } from "../state/board";
import type { Board, OfficeLayout } from "../state/layout";
import { useActivityText } from "../text";
import { FONT, roundedRect, useCanvasTexture, wrap } from "./labels";
import { podColor } from "./palette";

export const BOARD_PX: [number, number] = [1024, 512];

/** Draw one board (exported for the tests, which have no 2D canvas and pass a recording one). */
export function drawBoard(ctx: CanvasRenderingContext2D, w: number, h: number, view: BoardView | undefined, accent: string, words: { title: string; empty: string; more: (n: number) => string }) {
  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = accent;
  ctx.fillRect(0, 0, w, 10);
  ctx.textBaseline = "middle";
  ctx.fillStyle = "#0f172a";
  ctx.font = `700 34px ${FONT}`;
  ctx.fillText(words.title, 28, 44, 200);
  if (!view) {
    ctx.fillStyle = "#64748b";
    ctx.font = `500 30px ${FONT}`;
    ctx.textAlign = "center";
    ctx.fillText(words.empty, w / 2, h / 2, w - 80);
    ctx.textAlign = "left";
    return;
  }
  ctx.font = `500 26px ${FONT}`;
  ctx.fillStyle = "#334155";
  ctx.fillText(wrap(ctx, view.text, w - 300, 1)[0] ?? "", 240, 44, w - 280);
  const { nodes, depth, hidden } = view.tree;
  const top = 100;
  const rowH = Math.min(110, (h - top - 30) / Math.max(1, depth + 1));
  const boxW = Math.max(90, Math.min(180, (w - 80) / Math.max(1, nodes.filter((n) => n.depth === depth).length + 1)));
  const boxH = Math.min(56, rowH - 18);
  const at = (i: number) => ({ x: 40 + boxW / 2 + nodes[i]!.x * (w - 80 - boxW), y: top + nodes[i]!.depth * rowH + boxH / 2 });
  ctx.lineWidth = 4;
  ctx.strokeStyle = "#94a3b8";
  nodes.forEach((n, i) => {
    if (n.parent < 0) return;
    const a = at(n.parent);
    const b = at(i);
    ctx.beginPath();
    ctx.moveTo(a.x, a.y + boxH / 2);
    ctx.bezierCurveTo(a.x, a.y + boxH / 2 + 24, b.x, b.y - boxH / 2 - 24, b.x, b.y - boxH / 2);
    ctx.stroke();
  });
  nodes.forEach((n, i) => {
    const p = at(i);
    ctx.fillStyle = STATE_COLORS[n.state] ?? "#94a3b8";
    roundedRect(ctx, p.x - boxW / 2, p.y - boxH / 2, boxW, boxH, 12);
    ctx.fill();
    if (n.mine) {
      ctx.lineWidth = 6;
      ctx.strokeStyle = accent;
      ctx.stroke();
    }
    ctx.fillStyle = "#0f172a";
    ctx.font = `700 ${Math.round(boxH * 0.38)}px ${FONT}`;
    ctx.textAlign = "center";
    ctx.fillText(n.agent, p.x, p.y, boxW - 12);
    ctx.textAlign = "left";
  });
  if (hidden > 0) {
    ctx.fillStyle = "#475569";
    ctx.font = `600 24px ${FONT}`;
    ctx.fillText(words.more(hidden), w - 160, h - 24, 150);
  }
}

const BoardMesh = memo(function BoardMesh({ board, view }: { board: Board; view: BoardView | undefined }) {
  const { t } = useActivityText();
  const accent = podColor(board.teamId);
  const key = view ? `${view.runId}|${view.text}|${view.tree.hidden}|${view.tree.nodes.map((n) => `${n.taskId}:${n.state}`).join(",")}` : "empty";
  const texture = useCanvasTexture(BOARD_PX[0], BOARD_PX[1], (ctx, w, h) => drawBoard(ctx, w, h, view, accent, { title: t("office.board.title"), empty: t("office.board.empty"), more: (count) => t("office.board.more", { count }) }), `${key}|${t("office.board.title")}`);
  return (
    <group name={`board-${board.teamId ?? board.roomId}`} position={[board.x, board.y, board.z]} rotation={[0, board.yaw, 0]} userData={{ runId: view?.runId ?? null, nodes: view?.tree.nodes.length ?? 0, states: view?.tree.nodes.map((n) => n.state) ?? [] }}>
      <mesh position={[0, 0, -0.012]}>
        <boxGeometry args={[board.width + 0.1, board.height + 0.1, 0.03]} />
        <meshStandardMaterial color="#94a3b8" roughness={0.4} metalness={0.5} />
      </mesh>
      <mesh name={`board-face-${board.teamId ?? board.roomId}`}>
        <planeGeometry args={[board.width, board.height]} />
        <meshBasicMaterial map={texture} toneMapped={false} />
      </mesh>
      <mesh position={[0, -board.height / 2 - 0.06, 0.04]}>
        <boxGeometry args={[board.width * 0.8, 0.03, 0.08]} />
        <meshStandardMaterial color="#64748b" roughness={0.5} />
      </mesh>
    </group>
  );
});

export function Boards({ layout, boards }: { layout: OfficeLayout; boards: Readonly<Record<string, BoardView>> }) {
  return (
    <group name="boards">
      {layout.boards.map((b) => (
        <BoardMesh key={b.id} board={b} view={b.teamId ? boards[b.teamId] : undefined} />
      ))}
    </group>
  );
}
