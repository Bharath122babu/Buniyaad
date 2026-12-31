import { registerOfficeStrings } from "../strings";
// Shown instead of the office where WebGL 2 is missing, or the renderer could not start: a plain
// message (there is no 2D office), with the Workbench, which shows the same runs, one click away.
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

registerOfficeStrings();

const link =
  "inline-flex min-h-11 items-center justify-center rounded-lg px-4 py-2 text-base font-semibold focus-visible:outline-4 focus-visible:outline-green-500";

export function NoWebGL({ kind = "missing", onRetry }: { kind?: "missing" | "lost"; onRetry?: () => void }) {
  const { t } = useTranslation();
  const k = kind === "lost" ? "office.lost" : "office.noWebgl";
  return (
    <main className="flex min-h-dvh items-center justify-center bg-slate-900 p-8 text-slate-100">
      <section aria-labelledby="office-nowebgl" className="flex max-w-xl flex-col gap-4 rounded-2xl border border-slate-700 bg-slate-800 p-8">
        <h1 id="office-nowebgl" className="text-2xl font-bold">
          {t(`${k}.title`)}
        </h1>
        <p className="text-lg text-slate-300">{t(`${k}.body`)}</p>
        <div className="flex flex-wrap gap-3">
          {onRetry && (
            <button type="button" onClick={onRetry} className={`${link} bg-white text-slate-900 hover:bg-slate-200`}>
              {t("office.lost.retry")}
            </button>
          )}
          <Link to="/launch" className={link+" bg-green-800"}>My businesses · मेरे व्यवसाय</Link>
          <Link to="/floor" className={link+" bg-teal-700"}>Company floor · tasks and terminal</Link>
          <Link to="/workbench" className={`${link} bg-green-600 text-white hover:bg-green-700`}>
            {t("office.noWebgl.workbench")}
          </Link>
          <Link to="/home" className={`${link} border border-slate-500 text-slate-100 hover:bg-slate-700`}>
            {t("office.noWebgl.home")}
          </Link>
        </div>
      </section>
    </main>
  );
}
