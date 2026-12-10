export function warehousePath(path, access) {
  const withoutWarehouse = path.replace(/^\/(cas|bgd)(?=\/|$)/, "");
  return `/${access}${withoutWarehouse && withoutWarehouse !== "/" ? withoutWarehouse : "/dashboard"}`;
}

export function excelImportDetailId(path) {
  return path.match(/^\/(?:clearance|label)-import-history\/detail\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/i)?.[1] ?? null;
}

export function awbRescanDetailId(path) {
  return path.match(/^\/awb\/rescan\/(\d+)$/)?.[1] ?? null;
}

export const excelImportPaths = ["/clearance-import-history", "/label-import-history"];
