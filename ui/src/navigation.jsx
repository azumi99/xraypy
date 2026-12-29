import { BellIcon, BoxIcon, ClearanceIcon, DailyReportIcon, PrinterIcon, QueueIcon, SettingsIcon, TableIcon, VideoIcon } from "./icons";
import { awbRescanDetailId, excelImportDetailId, excelImportPaths } from "./routes";

const TABS = [
  { path: "/dashboard", roles: ["operator", "bc"], label: "Dashboard", icon: <BoxIcon /> },
  { path: "/live", roles: ["operator", "bc"], label: "Xray", icon: <VideoIcon /> },
  { path: "/awb", roles: ["operator", "bc"], label: "Queue AWB", icon: <QueueIcon /> },
  { path: "/matrix", roles: ["operator", "bc"], label: "Matrix", icon: <TableIcon /> },
  { path: "/daily-report", roles: ["operator"], label: "Rekap Harian", icon: <DailyReportIcon /> },
  { path: "/labels", roles: ["operator", "bc", "label_print", "general_label_print"], label: "Print Label", icon: <PrinterIcon /> },
  { path: "/clearance-type", roles: ["operator", "label_print", "general_label_print"], label: "Upload AJU", icon: <ClearanceIcon /> },
  { path: "/users", roles: ["admin"], label: "Manajemen User", icon: <SettingsIcon /> },
  { path: "/clearance-import-history", roles: ["admin"], label: "Riwayat Upload AJU", icon: <ClearanceIcon /> },
  { path: "/label-import-history", roles: ["admin"], label: "Riwayat Import Print Label", icon: <PrinterIcon /> },
  { path: "/whatsapp", roles: ["admin"], label: "Notifikasi WhatsApp", icon: <BellIcon /> },
  { path: "/settings", roles: ["admin", "operator", "bc", "general_label_print"], label: "Setting", icon: <SettingsIcon /> },
];

export const PAGE_TITLES = Object.fromEntries(TABS.map(({ path, label }) => [path, label]));

export function menusForRole(role = "operator") {
  return TABS.filter((tab) => tab.roles.includes(role));
}

export function grantableMenus(role = "operator") {
  if (role === "operator" || role === "admin" || role === "general_label_print") return menusForRole(role);
  if (role === "bc" || role === "label_print") {
    return TABS.filter(({ path }) => ["/dashboard", "/awb", "/matrix", "/labels", "/clearance-type"].includes(path)
      || (role === "bc" && ["/live", "/daily-report", "/settings"].includes(path)) || (role === "label_print" && path === "/settings"));
  }
  return [];
}

export function menusForUser(user) {
  const menus = user.menu_access == null ? menusForRole(user.role)
    : grantableMenus(user.role).filter((menu) => user.menu_access.includes(menu.path) || (["bc", "general_label_print"].includes(user.role) && menu.path === "/settings"));
  if (user.role !== "label_print") return menus;
  if (!user.pjt_code) return menus.filter(({ path }) => path !== "/settings");
  return user.menu_access == null ? [...menus, TABS.find(({ path }) => path === "/settings")] : menus;
}

export function canOpenMenu(path, menus) {
  return menus.some((menu) => menu.path === path ||
    (menu.path === "/labels" && path === "/labels/guide") ||
    (excelImportPaths.includes(menu.path) && path.startsWith(`${menu.path}/detail/`) && excelImportDetailId(path) !== null) ||
    (menu.path === "/awb" && (/^\/awb\/\d+$/.test(path) || path === "/awb/rescan" || awbRescanDetailId(path) !== null)));
}
