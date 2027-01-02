import { NavLink, Outlet, useParams } from "react-router-dom";

// Desktop judge console (design v3, F10). English only: it is shown to judges, not founders.
export function StudioLayout() {
  const { businessId = "" } = useParams();
  const link = "rounded-lg px-3 py-2 text-sm font-medium";
  return (
    <div className="min-h-dvh bg-white text-gray-900">
      <header className="flex flex-wrap items-center gap-3 border-b border-gray-200 px-6 py-3">
        <span className="font-bold text-green-800">Buniyaad Studio</span>
        <NavLink className={link} to="/office">3D office</NavLink>
        <NavLink className={link} to="/planboard">Plan Board</NavLink>
        <NavLink className={link} to="/launch">My businesses</NavLink>
        {businessId && (
          <>
            <NavLink className={link} to={`/studio/${businessId}/summary`}>Summary</NavLink>
            <NavLink className={link} to={`/studio/${businessId}/orders`}>Orders & cash</NavLink>
            <NavLink end to={`/studio/${businessId}`} className={({ isActive }) => `${link} ${isActive ? "bg-green-50 text-green-800" : "text-gray-700 hover:bg-gray-50"}`}>
              Business plan
            </NavLink>
            <NavLink to={`/studio/${businessId}/history`} className={({ isActive }) => `${link} ${isActive ? "bg-green-50 text-green-800" : "text-gray-700 hover:bg-gray-50"}`}>
              History
            </NavLink>
          </>
        )}
        <NavLink to="/studio/eval" className={({ isActive }) => `${link} ${isActive ? "bg-green-50 text-green-800" : "text-gray-700 hover:bg-gray-50"}`}>
          Eval
        </NavLink>
        <NavLink to="/workbench" className={({ isActive }) => `${link} ${isActive ? "bg-green-50 text-green-800" : "text-gray-700 hover:bg-gray-50"}`}>
          Workbench
        </NavLink>
      </header>
      <main className="p-6">
        <Outlet />
      </main>
    </div>
  );
}
