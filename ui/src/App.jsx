import casLogo from "./assets/warehouse-cas.png";
import bgdLogo from "./assets/warehouse-bgd.png";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import api, { post } from "./api";
import { useStream } from "./hooks/useStream";
import useRescanPush from "./hooks/useRescanPush";
import LiveTab from "./components/LiveTab";
import LiveMonitor from "./components/LiveMonitor";
import AwbTab from "./components/AwbTab";
import RescanQueueTab from "./components/RescanQueueTab";
import RescanNotifications from "./components/RescanNotifications";
import SuccessToast from "./components/SuccessToast";
import Badge from "./components/Badge";
import TableActionButton from "./components/TableActionButton";
import MatrixTab from "./components/MatrixTab";
import { BoxIcon } from "./icons";
import { canOpenMenu, menusForUser, PAGE_TITLES } from "./navigation";
import AwbDetailPage from "./components/AwbDetailPage";
import ClearanceTypeTab from "./components/ClearanceTypeTab";
import LabelsTab from "./components/LabelsTab";
import PrintLabelGuide from "./components/PrintLabelGuide";
import { awbRescanDetailId, excelImportDetailId, excelImportPaths, warehousePath } from "./routes";
import { rescanFromAwb, RESCAN_REQUESTS_CHANGED } from "./awbRescans";
import { isRescanEvent } from "./awbEvents";
import SettingsTab from "./components/SettingsTab";
import MfaSettings from "./components/MfaSettings";
import AccountSettings from "./components/AccountSettings";
import ApiDocsSettings from "./components/ApiDocsSettings";
import UsersTab from "./components/UsersTab";
import WhatsAppTab from "./components/WhatsAppTab";
import ExcelImportHistory from "./components/ExcelImportHistory";
const DailyReportTab = lazy(() => import("./components/DailyReportTab"));
const Dashboard = lazy(() => import("./components/Dashboard"));

/** Router ringan berbasis History API — URL ikut berubah ke /namahalaman. */
export function usePathRoute() {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const navigate = (to) => {
    if (to === window.location.pathname) return;
    window.history.pushState({}, "", to);
    setPath(to);
  };
  return [path, navigate];
}

export default function App() {
  const [auth, setAuth] = useState(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setError("");
    fetch("/api/auth/session", { credentials: "same-origin", cache: "no-store" })
      .then(async (response) => {
        if (response.status === 401) return null;
        if (!response.ok) throw new Error();
        const session = await response.json();
        if (session.authenticated === false) return null;
        const user = session.user ?? session;
        if (!["cas", "bgd"].includes(user?.access)) throw new Error();
        return user;
      })
      .then((user) => { if (!cancelled) setAuth(user || false); })
      .catch(() => { if (!cancelled) setError("Tidak dapat memuat sesi. Coba lagi."); });
    return () => { cancelled = true; };
  }, [retry]);

  const [captcha, setCaptcha] = useState(null);
  const [captchaToken, setCaptchaToken] = useState("");
  const [widgetError, setWidgetError] = useState("");
  const captchaContainer = useRef(null);
  const captchaWidget = useRef(null);
  const [captchaError, setCaptchaError] = useState(false);
  const loadCaptcha = useCallback(async (signal) => {
    setCaptcha(null);
    setCaptchaToken("");
    setCaptchaError(false);
    try {
      const challenge = await api("/auth/captcha", { signal, cache: "no-store" });
      if (!signal?.aborted) setCaptcha(challenge);
    } catch {
      if (!signal?.aborted) setCaptchaError(true);
    }
  }, []);
  useEffect(() => {
    if (auth !== false) return;
    const controller = new AbortController();
    void loadCaptcha(controller.signal);
    return () => controller.abort();
  }, [auth, loadCaptcha]);

  const [mfaChallenge, setMfaChallenge] = useState("");
  const [mfaCode, setMfaCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const siteKey = auth === false && !mfaChallenge ? captcha?.site_key : null;
  useEffect(() => {
    if (!siteKey) return;
    setWidgetError("");
    const script = document.createElement("script");
    const render = () => {
      if (!captchaContainer.current || !window.turnstile) return;
      captchaWidget.current = window.turnstile.render(captchaContainer.current, {
        sitekey: siteKey,
        action: "web_login",
        size: "flexible",
        callback: (token) => {
          setWidgetError("");
          setCaptchaToken(token);
        },
        "expired-callback": () => setCaptchaToken(""),
        "error-callback": (code) => {
          setCaptchaToken("");
          setWidgetError(String(code || "unknown"));
        },
      });
    };
    if (window.turnstile) render();
    else {
      script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      script.async = true;
      script.onload = render;
      script.onerror = () => setWidgetError("script");
      document.head.appendChild(script);
    }
    return () => {
      script.onload = script.onerror = null;
      script.remove();
      if (captchaWidget.current !== null) window.turnstile?.remove(captchaWidget.current);
      captchaWidget.current = null;
    };
  }, [siteKey]);

  async function login(event) {
    event.preventDefault();
    if (!captcha || (siteKey && !captchaToken)) return;
    setError("");
    setPending(true);
    try {
      const response = await fetch("/api/auth/web-login", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password, captcha_token: captchaToken }) });
      if (!response.ok) throw new Error(response.status === 422
        ? "Verifikasi Turnstile gagal atau kedaluwarsa."
        : "Login gagal. Periksa email dan password Anda.");
      setPassword("");
      const data = await response.json();
      if (data.mfa_required) {
        setCaptchaToken("");
        setMfaChallenge(data.challenge);
        return;
      }
      setAuth(null);
      setRetry((value) => value + 1);
    } catch (error) {
      setError(error.message === "Failed to fetch" ? "Login gagal. Periksa koneksi Anda." : error.message);
      setCaptchaToken("");
      if (captchaWidget.current !== null) window.turnstile?.reset(captchaWidget.current);
    }
    finally { setPending(false); }
  }

  async function verifyMfa(event) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      const response = await fetch("/api/auth/web-mfa", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ challenge: mfaChallenge, code: mfaCode.trim() }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Periksa kembali kode Anda.");
      resetMfa();
      setAuth(null);
      setRetry((value) => value + 1);
    } catch (cause) {
      setError(cause.message);
    } finally {
      setPending(false);
    }
  }

  function resetMfa() {
    setMfaChallenge("");
    setMfaCode("");
    setUseRecovery(false);
    setError("");
  }

  async function logout() {
    setError("");
    setPending(true);
    try {
      const response = await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
      if (!response.ok) throw new Error();
      setAuth(false);
    } catch { setError("Logout gagal. Coba lagi."); }
    finally { setPending(false); }
  }

  if (auth === null) return <div className="min-h-screen grid place-items-center p-4">{error ? <div role="alert">{error} <button className="btn-ghost" onClick={() => setRetry((value) => value + 1)}>Coba lagi</button></div> : <span role="status">Memuat...</span>}</div>;
  if (auth === false && mfaChallenge) return (
    <main className="min-h-screen grid place-items-center p-4">
      <form onSubmit={verifyMfa} className="panel w-full max-w-sm flex flex-col gap-4">
        <div>
          <div className="text-muted text-xs font-bold uppercase tracking-wider">Xray Cargo</div>
          <h1 className="text-2xl font-extrabold mt-2">Verifikasi dua langkah</h1>
        </div>
        <label htmlFor="mfa-login-code" className="text-sm font-bold">
          {useRecovery ? "Kode pemulihan" : "Kode Authenticator 6 digit"}
        </label>
        <input id="mfa-login-code" className="field" autoComplete="one-time-code"
          inputMode={useRecovery ? "text" : "numeric"} maxLength={useRecovery ? 64 : 6}
          minLength={6} pattern={useRecovery ? undefined : "[0-9]{6}"} required autoFocus
          value={mfaCode} onChange={(event) => setMfaCode(event.target.value)} />
        {error && <p role="alert" className="text-sm text-bad">{error}</p>}
        <button className="btn-clay" type="submit" disabled={pending}>{pending ? "Memverifikasi…" : "Verifikasi"}</button>
        <button className="btn-ghost" type="button" disabled={pending} onClick={() => {
          setUseRecovery(!useRecovery);
          setMfaCode("");
          setError("");
        }}>{useRecovery ? "Gunakan Authenticator" : "Gunakan kode pemulihan"}</button>
        <button className="btn-ghost" type="button" disabled={pending} onClick={resetMfa}>Kembali ke login</button>
      </form>
    </main>
  );
  if (!auth) return (
    <main className="min-h-screen grid place-items-center p-4">
      <form onSubmit={login} className="panel w-full max-w-sm flex flex-col gap-4">
        <div>
          <div className="text-muted text-xs font-bold uppercase tracking-wider">Xray Cargo</div>
          <h1 className="text-2xl font-extrabold mt-2">Login akses</h1>
        </div>
        <label htmlFor="email" className="text-sm font-bold">Email</label>
        <input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} className="w-full rounded-xl border-2 border-[var(--border)] bg-[var(--bg-cream)] px-3 py-3 text-[var(--text)] focus:outline-2 focus:outline-[var(--cta)]" />
        <label htmlFor="password" className="text-sm font-bold">Password</label>
        <input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className="w-full rounded-xl border-2 border-[var(--border)] bg-[var(--bg-cream)] px-3 py-3 text-[var(--text)] focus:outline-2 focus:outline-[var(--cta)]" />
        {siteKey && <div ref={captchaContainer} />}
        {(captchaError || widgetError) && <p role="alert" className="text-sm text-red-400">
          {widgetError === "110200"
            ? `Cloudflare belum mengizinkan hostname ${window.location.hostname} (110200).`
            : widgetError && /^\d+$/.test(widgetError)
              ? `Verifikasi Cloudflare gagal (${widgetError}).`
              : "Verifikasi Cloudflare tidak dapat dimuat."}{" "}
          {widgetError !== "110200" && <button type="button" className="underline" onClick={() => {
            setWidgetError("");
            if (captchaWidget.current !== null) window.turnstile?.reset(captchaWidget.current);
            else window.location.reload();
          }}>Coba lagi</button>}
        </p>}
        {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
        <button className="btn-clay" type="submit" disabled={pending || !captcha || Boolean(siteKey && !captchaToken)}>{pending ? "Memuat..." : "Masuk"}</button>
      </form>
    </main>
  );
  return <AuthenticatedApp user={auth} onAccountChanged={setAuth} onLogout={logout} logoutError={error} logoutPending={pending} />;
}

function AuthenticatedApp({ user, onAccountChanged, onLogout, logoutError, logoutPending }) {
  const [currentPath, navigateRoute] = usePathRoute();
  const readOnly = user.role === "bc";
  const canDeleteWaiting = user.warehouses?.length > 1; // the API accepts only multiple warehouse accounts
  const admin = user.role === "admin";
  const generalPrint = user.role === "general_label_print";
  const printOnly = user.role === "label_print" || generalPrint;
  const requestedPath = warehousePath(currentPath, user.access);
  const requestedPage = requestedPath.slice(user.access.length + 1);
  const labelsPath = warehousePath("/labels", user.access);
  const guidePath = `${labelsPath}/guide`;
  const clearancePath = warehousePath("/clearance-type", user.access);
  const settingsPath = warehousePath("/settings", user.access);
  const menus = menusForUser(user);
  const rolePath = printOnly ? ([guidePath, clearancePath].includes(requestedPath) || ((user.pjt_code || generalPrint) && requestedPath === settingsPath)
    ? requestedPath : labelsPath) : readOnly && requestedPage !== "/awb/rescan" && !awbRescanDetailId(requestedPage) && !/^\/(?:dashboard|live|awb(?:\/\d+)?|matrix|settings|labels(?:\/guide)?)$/.test(requestedPage)
    ? warehousePath("/dashboard", user.access)
    : (["/users", "/whatsapp"].includes(requestedPage) || excelImportPaths.includes(`/${requestedPage.split("/")[1]}`))
      ? warehousePath("/dashboard", user.access) : requestedPath;
  const canOpenRequested = canOpenMenu(requestedPage, menus);
  const defaultPage = menus[0]?.path ?? "/no-access";
  const canonicalPath = admin
    ? (canOpenRequested ? requestedPage : defaultPage)
    : user.menu_access == null ? rolePath
    : canOpenRequested ? requestedPath : warehousePath(defaultPage, user.access);
  const path = admin ? canonicalPath : canonicalPath.slice(user.access.length + 1);
  const showingPrintGuide = path === "/labels/guide";
  const [queuePreset, setQueuePreset] = useState("");
  const navigate = (to, preset = "") => {
    setQueuePreset(preset);
    navigateRoute(admin ? to : `/${user.access}${to}`);
  };
  useEffect(() => {
    if (canonicalPath !== currentPath) {
      window.history.replaceState({}, "", canonicalPath + window.location.search + window.location.hash);
      window.dispatchEvent(new PopStateEvent("popstate"));
    }
  }, [canonicalPath, currentPath]);
  const tab = path.replace(/^\/+/, "").split("/")[0] || "live";
  const activePath = path === "/no-access" ? path : `/${tab}` in PAGE_TITLES ? `/${tab}` : "/live";
  const awbDetailMatch = path.match(/^\/awb\/(\d+)$/);
  const awbDetailId = awbDetailMatch ? Number(awbDetailMatch[1]) : null;
  const canViewRescan = !printOnly && !admin && canOpenMenu("/awb", menus);
  const rescanDetailId = canViewRescan ? awbRescanDetailId(path) : null;
  const awbView = path === "/awb/rescan" ? "rescan" : "queue";
  const streamAccess = menus.some((menu) => ["/live", "/dashboard", "/awb", "/matrix"].includes(menu.path));
  const { frames, connected, waitingEventsAvailable, onEvent } = useStream(streamAccess);
  // Database changes reach the browser over the WebSocket; poll only while that path is down.
  const realtime = connected && waitingEventsAvailable;
  const realtimeRef = useRef(realtime);
  realtimeRef.current = realtime;
  const [rescanItems, setRescanItems] = useState([]);
  const [rescanLoadError, setRescanLoadError] = useState(false);
  const [rescanCount, setRescanCount] = useState(0);
  const [notificationItems, setNotificationItems] = useState([]);
  const [pushNotice, setPushNotice] = useState(null);
  const closePushNotice = useCallback(() => setPushNotice(null), []);
  const seenPushes = useRef(new Set());
  const showRescanNotice = useCallback(({ id, notificationId, body }) => {
    if (seenPushes.current.has(notificationId)) return false;
    if (seenPushes.current.size >= 100) seenPushes.current.clear();
    seenPushes.current.add(notificationId);
    setPushNotice({ id, notificationId, warehouse: user.access, email: user.email, body });
    return true;
  }, [user.access, user.email]);

  const handlePush = useCallback((data) => {
    if (data?.kind !== "awb.rescan_requested" || data.warehouse !== user.access
        || !/^\d+$/.test(data.awb_id) || !/^\d+$/.test(data.notification_id)) return;
    if (showRescanNotice({ id: data.awb_id, notificationId: String(data.notification_id), body: data.body })) {
      window.dispatchEvent(new Event(RESCAN_REQUESTS_CHANGED));
    }
  }, [showRescanNotice, user.access]);
  const push = useRescanPush(canViewRescan, user, handlePush);

  useEffect(() => {
    seenPushes.current.clear();
  }, [user.access, user.email]);

  useEffect(() => {
    if (!canViewRescan) return;
    const controller = new AbortController();
    setNotificationItems([]);
    setRescanCount(0);
    let observedInbox = false;
    const refresh = () => {
      api("/notifications", { signal: controller.signal, cache: "no-store" })
        .then(({ items, unread_count }) => {
          if (controller.signal.aborted) return;
          setNotificationItems(items.map(rescanFromAwb).filter(Boolean));
          setRescanCount(unread_count ?? 0);
          // On load the bell already accounts for existing unread requests.
          const unread = items.filter((item) => !item.read_at && item.status === "RESCAN");
          if (observedInbox) {
            const next = unread.find((item) => !seenPushes.current.has(String(item.notification_id)));
            if (next) {
              const shipment = next.hawb_number ? ` HAWB ${next.hawb_number}` : "";
              const piece = next.part == null ? "" : ` · Koli ${next.part}${next.total == null ? "" : `/${next.total}`}`;
              showRescanNotice({
                id: next.id, notificationId: String(next.notification_id), body: `Rescan${shipment}${piece}`,
              });
            }
          } else {
            unread.forEach((item) => seenPushes.current.add(String(item.notification_id)));
            observedInbox = true;
          }
        })
        .catch(() => {});
      api("/awb/rescans", { signal: controller.signal, cache: "no-store" })
        .then(({ items }) => {
          if (controller.signal.aborted) return;
          const next = items.map(rescanFromAwb).filter(Boolean);
          setRescanItems((current) => JSON.stringify(current) === JSON.stringify(next) ? current : next);
          setRescanLoadError(false);
        })
        .catch(() => { if (!controller.signal.aborted) setRescanLoadError(true); });
    };
    refresh();
    let pending;
    const unsubscribe = onEvent((event) => {
      if (!isRescanEvent(event)) return;
      clearTimeout(pending);
      pending = setTimeout(refresh, 500);
    });
    const interval = setInterval(() => { if (!realtimeRef.current) refresh(); }, 15000);
    window.addEventListener(RESCAN_REQUESTS_CHANGED, refresh);
    return () => {
      controller.abort();
      clearTimeout(pending);
      clearInterval(interval);
      unsubscribe();
      window.removeEventListener(RESCAN_REQUESTS_CHANGED, refresh);
    };
  }, [canViewRescan, showRescanNotice, onEvent]);
  useEffect(() => {
    const id = rescanDetailId ?? awbDetailId;
    if (!canViewRescan || !id) return;
    post(`/notifications/read/${id}`)
      .then(() => window.dispatchEvent(new Event(RESCAN_REQUESTS_CHANGED)))
      .catch(() => {});
  }, [canViewRescan, rescanDetailId, awbDetailId, user.access]);
  const importDetailId = excelImportDetailId(path);
  const [switchingWarehouse, setSwitchingWarehouse] = useState(false);
  const [warehouseError, setWarehouseError] = useState("");
  async function switchWarehouse(warehouse) {
    setSwitchingWarehouse(true);
    setWarehouseError("");
    try {
      const response = await fetch("/api/auth/warehouse", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ warehouse }),
      });
      if (!response.ok) throw new Error("Gudang gagal diganti.");
      window.location.assign(warehousePath(path, warehouse));
    } catch {
      setWarehouseError("Gudang gagal diganti. Coba lagi.");
      setSwitchingWarehouse(false);
    }
  }
  const [session, setSession] = useState(null);
  const [menuOpen, setMenuOpen] = useState(false);
  useEffect(() => setMenuOpen(false), [currentPath]);
  const [theme, setTheme] = useState(() => {
    try { return localStorage.getItem("xray-theme") === "light" ? "light" : "dark"; }
    catch { return "dark"; }
  });
  const liveAccess = menus.some((menu) => menu.path === "/live");
  const monitor = user.live_monitor === true;

  const refreshSession = useCallback(async () => {
    if (streamAccess) setSession(await api("/session/state").catch(() => null));
  }, [streamAccess]);

  useEffect(() => { refreshSession(); }, [refreshSession]);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("xray-theme", theme); } catch { /* storage may be unavailable */ }
  }, [theme]);

  // Refresh session state on parcel activity.
  useEffect(
    () =>
      onEvent((m) => {
        if (m.type?.startsWith("parcel.") || m.type?.startsWith("session.")) {
          refreshSession();
        }
      }),
    [onEvent, refreshSession],
  );

  return (
    <div className="min-h-screen md:flex">
      <aside className="bg-[var(--bg)] border-b-2 md:border-b-0 md:border-r-2 border-[var(--border)] px-4 py-4 flex flex-col gap-4 md:overflow-y-auto md:gap-6 md:w-60 md:h-screen md:sticky md:top-0 md:shrink-0">
        <div className="flex flex-col gap-3">
          <div className="flex gap-3 items-center px-1.5">
            <span className="grid place-items-center w-10 h-10 rounded-xl bg-[var(--secondary)] border-3 border-[var(--text)] shadow-[4px_4px_0_var(--text)] shrink-0 text-[var(--text)]">
              <BoxIcon />
            </span>
            <div className="flex min-w-0 flex-col items-start gap-0.5">
              <b className="block text-[16px] font-extrabold tracking-tight">Xray Cargo</b>
            </div>
            <button type="button" className="btn-ghost ml-auto min-h-11 md:hidden"
              aria-expanded={menuOpen} aria-controls="operator-menu" onClick={() => setMenuOpen((open) => !open)}>
              {menuOpen ? "Tutup menu" : "Menu"}
            </button>
          </div>
          {!admin && (user.access === "cas" || user.access === "bgd") && (
            <div className="self-start rounded-md bg-white px-2 py-1">
              <img className={`object-contain ${user.access === "bgd" ? "h-8 max-w-32" : "h-5 max-w-24"}`}
                src={user.access === "cas" ? casLogo : bgdLogo}
                alt={user.access === "cas" ? "CAS" : "PT. Mitra Adira Utama"} />
            </div>
          )}
        </div>
        <div id="operator-menu" className={`${menuOpen ? "flex" : "hidden"} flex-col gap-4 md:flex md:flex-1 md:gap-6`}>
        <nav aria-label="Navigasi utama" className="grid grid-cols-2 md:grid-cols-1 gap-1.5">
          {menus.map((t) => (
            <button
              key={t.path}
              className={`side-nav-item !w-full min-h-11 ${activePath === t.path ? "active" : ""}`}
              aria-current={activePath === t.path ? "page" : undefined}
              onClick={() => { setMenuOpen(false); navigate(t.path); }}
            >
              {t.icon}
              <span className="lbl">{(monitor || readOnly) && t.path === "/live" ? "Live Monitor" : t.label}</span>
            </button>
          ))}
        </nav>
        <div className="sidebar-footer md:mt-auto">
          <div className="sidebar-account">
            <div className="sidebar-account-heading"><span>{admin ? "ADMIN GLOBAL" : printOnly ? generalPrint ? "PRINT LABEL UMUM" : "PRINT LABEL" : readOnly ? "BEA CUKAI" : "AKUN OPERATOR"}</span><span className="sidebar-warehouse">{admin ? "CAS / BGD" : user.access.toUpperCase()}</span></div>
            {printOnly && user.pjt_code && <span className="sidebar-email">Kode PJT {user.pjt_code}</span>}
            <span className="sidebar-email">{user.email}</span>
            {user.warehouses?.length > 1 && <label className="mt-3 block text-xs font-bold">
              Gudang aktif
              <select className="field mt-1" value={user.access} disabled={switchingWarehouse}
                onChange={(event) => void switchWarehouse(event.target.value)}>
                {user.warehouses.map((warehouse) => <option key={warehouse} value={warehouse}>{warehouse.toUpperCase()}</option>)}
              </select>
            </label>}
            {warehouseError && <p role="alert" className="source-error">{warehouseError}</p>}
            <button type="button" className="sidebar-logout" onClick={onLogout} disabled={logoutPending}>{logoutPending ? "Memuat..." : "Logout"}</button>
            {logoutError && <p role="alert" className="text-sm text-red-400">{logoutError}</p>}
          </div>
          {streamAccess && !(monitor && activePath === "/live") && <div className="sidebar-status">
            <div className="sidebar-status-row"><span>Koneksi</span><strong className={connected ? "sidebar-connected" : ""}><span className="sidebar-status-dot" />{connected ? "Terhubung" : "Terputus"}</strong></div>
            <div className="sidebar-status-row"><span>Sesi</span><strong>{session?.running ? "Aktif" : "Tidak aktif"}</strong></div>
            <div className="sidebar-session-info">{session?.batch_id ?? "Belum ada sesi"} · {session?.parcel_count ?? 0} paket</div>
          </div>}
          <button
            type="button"
            className="theme-switch"
            role="switch"
            aria-checked={theme === "dark"}
            aria-label="Mode gelap"
            onClick={() => setTheme((current) => current === "dark" ? "light" : "dark")}
          >
            <span aria-hidden="true" className="theme-switch-track"><span className="theme-switch-thumb" /></span>
            {theme === "dark" ? "Dark" : "Light"}
          </button>
        </div>
        </div>
      </aside>

      <div className="flex-1 min-w-0">
        <div className="flex items-center justify-between gap-3 px-4 sm:px-7 pt-6">
          <div>
            {awbDetailId || rescanDetailId ? (
              <button className="btn-ghost" onClick={() => navigate(rescanDetailId ? "/awb/rescan" : "/awb")}>← Kembali</button>
            ) : (
              <>
                <div className="text-muted text-xs font-bold uppercase tracking-[0.08em]">Xray Cargo</div>
                <h2 className="m-0 text-[21px] font-extrabold tracking-tight">
                  {(monitor || readOnly) && activePath === "/live" ? "Live Monitor" : showingPrintGuide ? "Panduan Cetak Label" : PAGE_TITLES[activePath] ?? 'Xray Cargo'}
                </h2>
              </>
            )}
          </div>
          {canViewRescan && <RescanNotifications key={`${user.access}:${path}`} items={notificationItems} count={rescanCount} push={push}
            onOpenDetail={(id) => navigate(`/awb/rescan/${id}`)} onOpenList={() => navigate("/awb/rescan")} />}
        </div>
        {canViewRescan && pushNotice?.warehouse === user.access && pushNotice.email === user.email && (
          <SuccessToast key={pushNotice.notificationId} title="Pengajuan Rescan" onClose={closePushNotice}
            action={Number(pushNotice.id) > 0 && (
              <button type="button" className="success-toast-action" onClick={() => {
                navigate(`/awb/rescan/${pushNotice.id}`);
                closePushNotice();
              }}>Lihat detail</button>
            )}>
            {pushNotice.body || "Ada pengajuan rescan X-ray baru."}
          </SuccessToast>
        )}
        <main className="p-4 sm:px-7 pb-7 w-full min-w-0">
          {activePath === "/no-access" && <p className="panel" role="status">Belum ada menu yang diberikan ke akun ini.</p>}
          {activePath === "/dashboard" && <Suspense fallback={<div className="panel muted">Memuat dashboard…</div>}><Dashboard session={session} onEvent={onEvent} realtime={realtime} onOpenQueue={canViewRescan ? navigate : undefined} /></Suspense>}
          {monitor && liveAccess && activePath === "/live" && <LiveMonitor key={user.access} warehouse={user.access} onEvent={onEvent} canDelete={canDeleteWaiting}
            connected={connected} waitingEventsAvailable={waitingEventsAvailable} />}
          {!monitor && liveAccess && <div hidden={activePath !== "/live"}>
            <LiveTab key={user.access} warehouse={user.access} frames={frames} session={session}
              visible={activePath === "/live"} readOnly={readOnly} canDelete={canDeleteWaiting} onSessionChange={refreshSession} onEvent={onEvent}
              connected={connected} waitingEventsAvailable={waitingEventsAvailable} />
          </div>}
          {activePath === "/awb" && !awbDetailId && !rescanDetailId && (
            <div className="grid min-w-0 gap-3">
              {canViewRescan && <div className="label-workspace flex gap-2" role="group" aria-label="Tampilan Queue AWB">
                <TableActionButton primary={awbView === "queue"} aria-pressed={awbView === "queue"} onClick={() => navigate("/awb")}>Queue</TableActionButton>
                <div className="relative">
                  <TableActionButton primary={awbView === "rescan"} aria-pressed={awbView === "rescan"}
                    aria-label={`Rescan, ${rescanCount} notifikasi belum dibaca`} onClick={() => navigate("/awb/rescan")}>
                    Rescan
                  </TableActionButton>
                  {rescanCount > 0 && <span className="rescan-tab-count" aria-hidden="true"><Badge tone="warning">{rescanCount}</Badge></span>}
                </div>
              </div>}
              {canViewRescan && awbView === "rescan" ?
                <RescanQueueTab key={`${user.access}:${queuePreset}`} initialStatus={queuePreset} warehouse={user.access} items={rescanItems} loadError={rescanLoadError} onOpenDetail={(id) => navigate(`/awb/rescan/${id}`)} /> :
                <AwbTab key={`${user.access}:${queuePreset}`} initialCeisaStatus={queuePreset} warehouse={user.access} readOnly onChanged={refreshSession} onOpenDetail={(id) => navigate(`/awb/${id}`)} onEvent={onEvent} connected={connected} />}
            </div>
          )}
          {activePath === "/daily-report" && <Suspense fallback={<div className="panel muted">Memuat rekap…</div>}>
            <DailyReportTab key={user.access} />
          </Suspense>}
          {activePath === "/matrix" && <MatrixTab key={user.access} onEvent={onEvent} connected={connected} />}
          {activePath === "/labels" && (showingPrintGuide
            ? <PrintLabelGuide labelsPath={labelsPath} />
            : <LabelsTab printOnly={printOnly && !generalPrint} showPjtCode={generalPrint} accountPjtCode={user.pjt_code} guidePath={guidePath} />)}
          {activePath === "/clearance-type" && <ClearanceTypeTab key={user.access} warehouse={user.access} readOnly={readOnly || (printOnly && !generalPrint && !user.pjt_code)} canDownloadTemplate={!readOnly} />}
          {admin && activePath === "/users" && <UsersTab />}
          {admin && activePath === "/whatsapp" && <WhatsAppTab />}
          {admin && excelImportPaths.includes(activePath) &&
            <ExcelImportHistory key={activePath} global importId={importDetailId} labelImport={activePath === "/label-import-history"}
              onOpenDetail={(id) => navigate(id ? `${activePath}/detail/${id}` : activePath)} />}
          {admin && activePath === "/settings" && <div className="settings-page"><ApiDocsSettings /></div>}
          {!admin && activePath === "/settings" && <div className="settings-page">
            {!printOnly && !readOnly && <header className="settings-heading">
              <p>Warehouse <strong>{user.access.toUpperCase()}</strong></p>
              <span className="settings-refresh">Diperbarui setiap 5 detik</span>
            </header>}
            <AccountSettings email={user.email} onChanged={onAccountChanged} lockEmail={generalPrint} />
            <MfaSettings key={user.email} email={user.email} usesMobile={user.role === undefined} />
            {!printOnly && !readOnly && <SettingsTab warehouse={user.access} />}
          </div>}
          {(awbDetailId || rescanDetailId) && (
            <AwbDetailPage
              key={`${user.access}:${user.email}:${path}`}
              id={rescanDetailId ?? awbDetailId}
              rescanDetail={Boolean(rescanDetailId)}
              warehouse={user.access}
              readOnly
              canRescan={canViewRescan && user.role === "bc"}
              onBack={() => navigate(rescanDetailId ? "/awb/rescan" : "/awb")}
              onChanged={refreshSession}
            />
          )}
        </main>
      </div>
    </div>
  );
}
