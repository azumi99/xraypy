// Live Monitor shows every X-ray machine of a warehouse; ?mesin=<id> opens one machine.
const PARAM = "mesin";

export function streamPath(machineId, view, thumb = false) {
  const path = `/api/live-monitor/frames/watch/${encodeURIComponent(machineId)}/${view}`;
  return thumb ? `${path}?mode=thumb` : path;
}

export function machineFromSearch(search) {
  return new URLSearchParams(search).get(PARAM) || null;
}

export function machineSearch(search, machineId) {
  const params = new URLSearchParams(search);
  if (machineId) params.set(PARAM, machineId);
  else params.delete(PARAM);
  const value = params.toString();
  return value ? `?${value}` : "";
}

// A single-machine warehouse skips the grid; an unknown id falls back to the grid.
export function pickMachine(machines, requested) {
  if (machines.length === 1) return machines[0];
  return machines.find((machine) => machine.machine_id === requested) ?? null;
}
