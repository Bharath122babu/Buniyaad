import { lazy, Suspense, type ComponentType } from "react";
import { NoWebGL } from "../features/office/hud/NoWebGL";
import { Navigate, Outlet, createBrowserRouter } from "react-router-dom";

import { Change } from "../features/change/Change";
import { Talk } from "../features/intake/Talk";
import { AssetViewer } from "../features/kit/AssetViewer";
import { Home } from "../features/kit/Home";
import { Checks } from "../features/ledger/Checks";
import { Hisaab } from "../features/ledger/Hisaab";
import { Schemes } from "../features/schemes/Schemes";
import { Offline } from "../features/settings/Offline";
import { Settings } from "../features/settings/Settings";
import { WhatIf } from "../features/whatif/WhatIf";
import { Consent } from "../features/onboarding/Consent";
import { Welcome } from "../features/onboarding/Welcome";
import { useSession } from "../lib/session";
import { BareLayout, FounderLayout } from "./layouts/FounderLayout";

/** A lazy screen: one named export of a module that is loaded on first use. */
function pick<M extends Record<string, unknown>>(load: () => Promise<M>, name: keyof M & string) {
  return lazy(() => load().then((m) => ({ default: m[name] as ComponentType })));
}

// The Studio is desktop-only and kept out of the founder app's first load (design v3, F9).
const studio = () => import("../features/studio/StudioScreens");
const StudioLayout = pick(() => import("./layouts/StudioLayout"), "StudioLayout");
const StudioIndex = pick(studio, "StudioIndex");
const StudioGraph = pick(studio, "StudioGraph");
const StudioHistory = pick(studio, "StudioHistory");
const PlanBoard = pick(() => import("../features/plans/PlanBoard"), "PlanBoard");
const Summary = pick(() => import("../features/studio/Summary"), "Summary");
const Orders = pick(() => import("../features/studio/Orders"), "Orders");
const Checkout = pick(() => import("../features/studio/Orders"), "Checkout");
const Launch = pick(() => import("../features/intake/Launch"), "Launch");
const StudioEval = pick(studio, "StudioEval");
// The v4 agent screens are one lazy chunk of their own, loaded on first visit to /agents.
const agents = () => import("../features/agents/AgentScreens");
const AgentAsk = pick(agents, "AgentAsk");
const AgentGoal = pick(agents, "AgentGoal");
const AgentApprovals = pick(agents, "AgentApprovals");
const AgentSystem = pick(agents, "AgentSystem");
// The v5 Workbench is desktop-only and one lazy chunk of its own, loaded on first visit to /workbench.
const wb = () => import("../features/workbench");
const WorkbenchLayout = pick(wb, "WorkbenchLayout");
const WorkbenchRuns = pick(wb, "WorkbenchRuns");
const WorkbenchRun = pick(wb, "WorkbenchRun");
const WorkbenchScreen = pick(wb, "WorkbenchScreen");
const WorkbenchBrowser = pick(wb, "WorkbenchBrowser");
const WorkbenchTerminal = pick(wb, "WorkbenchTerminal");
const WorkbenchAgents = pick(wb, "WorkbenchAgents");
// The v6 3D office is the desktop home: its own lazy chunk (three.js and all), loaded only on /office.
const Floor = pick(() => import("../features/office/Floor"), "Floor");
const Projects = pick(() => import("../features/projects/Projects"), "Projects");
const WebGLOffice = pick(() => import("../features/office"), "OfficeScreen");
function OfficeScreen() {
  // Skip the entire renderer download on devices without WebGL 2.
  return typeof window !== "undefined" && "WebGL2RenderingContext" in window
    ? <WebGLOffice />
    : <NoWebGL />;
}

function RequireSession() {
  const ready = useSession((s) => s.token !== null && s.businessId !== null && s.businessId !== "");
  if (!ready && location.pathname === "/projects") sessionStorage.setItem("startProjects","1");
  return ready ? <Outlet /> : <Navigate to="/welcome" replace />;
}

function Lazy() {
  return (
    <Suspense fallback={<p className="p-6 text-gray-700">Loading…</p>}>
      <Outlet />
    </Suspense>
  );
}

// Every route of design v3, F2, plus the v4 agent screens, the v5 Workbench and the v6 office.
export const routes = [
  {path: "/order", element: <Suspense fallback="Opening menu…"><Checkout /></Suspense>},
  { path: "/", element: <Navigate to="/office" replace /> },
  {
    element: <BareLayout />,
    children: [
      { path: "/welcome", element: <Welcome /> },
      { path: "/consent", element: <Consent /> },
    ],
  },
  {
    element: <RequireSession />,
    children: [
      {
        // Full screen, outside the founder layout: the office's own dock leads to the other screens.
        element: <Lazy />,
        children: [{path:"/library",element:<PlanBoard/>},{path:"/planboard",element:<PlanBoard/>},{path:"/launch",element:<Launch/>},{path:"/floor",element:<Floor/>},{path:"/projects",element:<Projects/>},{ path: "/office", element: <OfficeScreen /> }],
      },
      {
        element: <FounderLayout />,
        children: [
          { path: "/home", element: <Home /> },
          { path: "/talk", element: <Talk /> },
          { path: "/kit/:kind", element: <AssetViewer /> },
          { path: "/change", element: <Change /> },
          { path: "/hisaab", element: <Hisaab /> },
          { path: "/checks", element: <Checks /> },
          { path: "/whatif", element: <WhatIf /> },
          { path: "/schemes", element: <Schemes /> },
          { path: "/settings", element: <Settings /> },
          { path: "/offline", element: <Offline /> },
          { path: "/agents", element: <AgentAsk /> },
          { path: "/agents/goals/:goalId", element: <AgentGoal /> },
          { path: "/agents/approvals", element: <AgentApprovals /> },
          { path: "/agents/system", element: <AgentSystem /> },
        ],
      },
    ],
  },
  {
    element: <Lazy />,
    children: [
      {
        path: "/studio",
        element: <StudioLayout />,
        children: [
          { index: true, element: <StudioIndex /> },
          { path: "eval", element: <StudioEval /> },
          { path: ":businessId", element: <StudioGraph /> },
          { path: ":businessId/summary", element: <Summary /> },
          { path: ":businessId/orders", element: <Orders /> },
          { path: ":businessId/history", element: <StudioHistory /> },
        ],
      },
      {
        path: "/workbench",
        element: <WorkbenchLayout />,
        children: [
          { index: true, element: <WorkbenchRuns /> },
          { path: "runs/:runId", element: <WorkbenchRun /> },
          { path: "screen", element: <WorkbenchScreen /> },
          { path: "browser", element: <WorkbenchBrowser /> },
          { path: "terminal", element: <WorkbenchTerminal /> },
          { path: "agents", element: <WorkbenchAgents /> },
        ],
      },
    ],
  },
  { path: "*", element: <Navigate to="/office" replace /> },
];

export const router = () => createBrowserRouter(routes);
