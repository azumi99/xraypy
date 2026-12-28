import { useEffect, useMemo, useRef, useState } from "react";
import api from "../api";
import { PJT_COMPANIES } from "../pjtCompanies";
import { grantableMenus, menusForRole, menusForUser } from "../navigation";
import { EMPTY_USER_FILTERS, ROLE_LABELS, filterUsers, userWarehouses } from "../userFilters";
import { AWB_PAGE_SIZES } from "./AwbPieceCells";
import Badge from "./Badge";
import PaginatedTable from "./PaginatedTable";
import TableActionButton from "./TableActionButton";
import TableFilterForm from "./TableFilterForm";
import TableWorkspace from "./TableWorkspace";

const EMPTY_USER = { email: "", access: "cas", role: "operator", active: true, password: "", pjt_code: "" };
const ROLE_TONES = { admin: "danger", operator: "info", bc: "warning", label_print: "pending", general_label_print: "pending", multiple_warehouse: "success" };
const FILTER_FIELDS = [
  ["role", "Role", "select", [["", "Semua role"], ...Object.entries(ROLE_LABELS)]],
  ["warehouse", "Warehouse", "select", [["", "Semua warehouse"], ["cas", "CAS"], ["bgd", "BGD"]]],
  ["status", "Status", "select", [["", "Semua status"], ["active", "Aktif"], ["inactive", "Nonaktif"]]],
];

function UserDialog({ draft, editing, busy, error, onChange, onSubmit, onClose }) {
  const dialog = useRef(null);
  useEffect(() => {
    if (!dialog.current.open) dialog.current.showModal();
  }, []);
  const set = (patch) => onChange({ ...draft, ...patch });
  const menus = grantableMenus(draft.role === "multiple_warehouse" ? "operator" : draft.role);
  const defaults = menusForRole(draft.role).map((menu) => menu.path);

  return <dialog ref={dialog} aria-labelledby="user-dialog-title"
    className="panel m-auto max-h-[calc(100%_-_2rem)] w-[44rem] max-w-[calc(100%_-_2rem)] overflow-y-auto text-[var(--text)] backdrop:bg-black/60"
    onClose={onClose} onCancel={(event) => { if (busy) event.preventDefault(); }}>
    <h3 id="user-dialog-title">{editing ? "Edit akun" : "Tambah akun"}</h3>
    {editing && <p className="muted mt-1 break-all text-sm">{draft.email}</p>}
    <form className="mt-5 grid gap-5" onSubmit={onSubmit}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 [&_.field]:block [&_.field]:h-9">
        {!editing && <label className="block text-xs font-bold sm:col-span-2">Email
          <input className="field mt-1" type="email" value={draft.email} required maxLength={254} autoFocus
            onChange={(event) => set({ email: event.target.value })} /></label>}
        <label className="block text-xs font-bold">Role
          <select className="field mt-1" value={draft.role} onChange={(event) => {
            const role = event.target.value;
            set({ role, access: role === "multiple_warehouse" ? "all" : draft.access === "all" ? "cas" : draft.access, menu_access: null });
          }}>
            {["operator", "bc", "label_print", "general_label_print", "multiple_warehouse"].map((role) => <option key={role} value={role}>{ROLE_LABELS[role]}</option>)}
          </select></label>
        <label className="block text-xs font-bold">Warehouse
          <select className="field mt-1" value={draft.access} disabled={draft.role === "multiple_warehouse"}
            onChange={(event) => set({ access: event.target.value })}>
            {draft.role === "multiple_warehouse" ? <option value="all">CAS dan BGD</option> : <>
              <option value="cas">CAS</option><option value="bgd">BGD</option>
            </>}
          </select></label>
        {["label_print", "operator", "multiple_warehouse"].includes(draft.role) && <label className="block text-xs font-bold">Kode PJT
          <select className="field mt-1" value={draft.pjt_code ?? ""} required={draft.role === "label_print"}
            onChange={(event) => set({ pjt_code: event.target.value })}>
            <option value="">{draft.role !== "label_print" ? "Tanpa kode PJT" : "Pilih kode PJT"}</option>
            {draft.pjt_code && !PJT_COMPANIES.some(([code]) => code === draft.pjt_code) &&
              <option value={draft.pjt_code}>{draft.pjt_code} (kode akun saat ini)</option>}
            {PJT_COMPANIES.map(([code, company]) => <option key={code} value={code}>{code} · {company}</option>)}
          </select></label>}
        <label className="block text-xs font-bold">{editing ? "Password baru (opsional)" : "Password (minimal 12 karakter)"}
          <input className="field mt-1" type="password" autoComplete="new-password" value={draft.password}
            required={!editing} minLength={12} maxLength={128} onChange={(event) => set({ password: event.target.value })} /></label>
      </div>
      <fieldset className="grid gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <legend className="text-sm font-bold">Akses Menu</legend>
          {draft.menu_access != null && <button type="button" className="btn-ghost"
            onClick={() => set({ menu_access: null })}>Gunakan akses bawaan role</button>}
        </div>
        {(draft.role === "bc" || draft.role === "label_print") && <p className="muted text-xs">Menu tambahan memberikan akses baca.</p>}
        <div className="grid grid-cols-1 gap-2 rounded-lg border border-[var(--border)] p-3 sm:grid-cols-2">
          {menus.map(({ path, label }) => (
            <label key={path} className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={draft.menu_access?.includes(path) ?? defaults.includes(path)}
                onChange={(event) => {
                  const menuAccess = draft.menu_access ?? defaults;
                  set({ menu_access: event.target.checked ? [...menuAccess, path] : menuAccess.filter((menu) => menu !== path) });
                }} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      {editing && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={draft.active}
        onChange={(event) => set({ active: event.target.checked })} /> Akun aktif</label>}
      {error && <p className="text-bad text-xs" role="alert">{error}</p>}
      <div className="flex flex-wrap justify-end gap-3">
        <button type="button" className="btn-ghost" disabled={busy} onClick={() => dialog.current.close()}>Batal</button>
        <button type="submit" className="btn-clay" disabled={busy}>{busy ? "Menyimpan…" : "Simpan"}</button>
      </div>
    </form>
  </dialog>;
}

export default function UsersTab() {
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [draft, setDraft] = useState(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [formError, setFormError] = useState("");
  const [notice, setNotice] = useState("");
  const [filters, setFilters] = useState(EMPTY_USER_FILTERS);
  const [applied, setApplied] = useState(EMPTY_USER_FILTERS);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(AWB_PAGE_SIZES[1]);

  const load = async () => {
    setLoading(true);
    setError("");
    try { setUsers(await api("/users", { cache: "no-store" })); }
    catch { setError("Daftar akun gagal dimuat."); }
    finally { setLoading(false); }
  };
  useEffect(() => { void load(); }, []);

  const filtered = useMemo(() => filterUsers(users, { ...applied, email: search }), [users, applied, search]);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const pageUsers = filtered.slice((page - 1) * pageSize, page * pageSize);
  const activeCount = users.filter((user) => user.active).length;

  const open = (user) => {
    setEditing(Boolean(user));
    setDraft(user ? { ...user, password: "" } : EMPTY_USER);
    setFormError("");
    setNotice("");
  };
  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    setFormError("");
    const { email, role, access, active, password, menu_access = null } = draft;
    const pjt_code = ["label_print", "operator", "multiple_warehouse"].includes(role) ? draft.pjt_code || null : undefined;
    try {
      const response = await fetch(editing ? `/api/users/${encodeURIComponent(email)}` : "/api/users", {
        method: editing ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(editing
          ? { role, access, active, password: password || null, pjt_code, menu_access }
          : { email, role, access, password, pjt_code, menu_access }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : data.detail?.[0]?.msg ?? "Periksa kembali data akun.");
      setUsers((previous) => [...previous.filter((user) => user.email !== data.email), data]
        .sort((a, b) => a.email.localeCompare(b.email)));
      setNotice(editing ? `Perubahan akun ${data.email} tersimpan.` : `Akun ${data.email} berhasil dibuat.`);
      setDraft(null);
    } catch (err) { setFormError(err.message || "Akun gagal disimpan."); }
    finally { setBusy(false); }
  };

  return <TableWorkspace>
    <section className="panel label-workspace">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3>Filter Akun</h3>
          <p className="muted mt-1 text-xs">{users.length} akun · {activeCount} aktif · {users.length - activeCount} nonaktif</p>
        </div>
        <TableActionButton primary disabled={busy} onClick={() => open()}>+ Tambah akun</TableActionButton>
      </div>
      <TableFilterForm fields={FILTER_FIELDS} values={filters}
        onChange={(key, value) => setFilters((current) => ({ ...current, [key]: value }))}
        onApply={() => { setApplied(filters); setPage(1); }}
        onReset={() => { setFilters(EMPTY_USER_FILTERS); setApplied(EMPTY_USER_FILTERS); setSearch(""); setPage(1); }} />
    </section>
    <section className="panel awb-table-panel w-full">
      {notice && <p role="status" className="text-ok text-sm">{notice}</p>}
      {error && <p role="alert" className="text-bad my-2 text-sm">{error}{" "}
        <button type="button" className="manifest-retry" onClick={load}>Coba lagi</button></p>}
      <div className="awb-toolbar flex flex-wrap items-center justify-between gap-3">
        <select className="select-clay" aria-label="Jumlah baris per halaman" value={pageSize}
          onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }}>
          {AWB_PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
        </select>
        <input type="search" className="field ml-auto w-full sm:w-72" aria-label="Cari akun berdasarkan email atau kode PJT"
          placeholder="Cari email atau kode PJT" value={search}
          onChange={(event) => { setSearch(event.target.value); setPage(1); }} />
      </div>
      <PaginatedTable label="Daftar akun, dapat digeser horizontal" page={Math.min(page, totalPages)} totalPages={totalPages}
        onPageChange={setPage} summary={`${filtered.length} dari ${users.length} akun`}>
        <thead><tr><th>#</th><th>Email</th><th>Role</th><th>Warehouse</th><th>Kode PJT</th><th>Akses Menu</th><th>Status</th><th>Aksi</th></tr></thead>
        <tbody>
          {pageUsers.map((user, index) => {
            const menus = menusForUser({ ...user, role: user.role === "multiple_warehouse" ? "operator" : user.role });
            const editable = user.role !== "admin";
            return <tr key={user.email} className={editable ? "cursor-pointer" : undefined}
              onClick={editable && !busy ? () => open(user) : undefined}>
              <td className="muted">{(page - 1) * pageSize + index + 1}</td>
              <td className="!text-left"><strong className="break-all">{user.email}</strong></td>
              <td><Badge tone={ROLE_TONES[user.role]}>{ROLE_LABELS[user.role] ?? user.role}</Badge></td>
              <td>{userWarehouses(user).map((warehouse) => warehouse.toUpperCase()).join(" · ")}</td>
              <td>{user.pjt_code || "—"}</td>
              <td><div className="mx-auto flex min-w-52 max-w-sm flex-wrap justify-center gap-1.5">
                {!user.active ? <span className="muted">Akses dinonaktifkan</span>
                  : user.role === "admin" ? <span className="muted">Semua menu</span>
                    : menus.length ? menus.map((menu) => <Badge key={menu.path} tone="neutral">{menu.label}</Badge>)
                      : <span className="muted">Belum ada akses menu</span>}
              </div></td>
              <td><Badge tone={user.active ? "success" : "danger"}>{user.active ? "Aktif" : "Nonaktif"}</Badge></td>
              <td>{editable ? <button type="button" className="btn-ghost" disabled={busy}
                onClick={(event) => { event.stopPropagation(); open(user); }}>Edit</button> : <span className="muted">—</span>}</td>
            </tr>;
          })}
          {!pageUsers.length && <tr><td colSpan={8} className="muted text-center !py-10">
            {loading ? "Memuat akun…" : error ? "Daftar akun belum tersedia." : users.length ? "Tidak ada akun yang cocok dengan filter." : "Belum ada akun."}
          </td></tr>}
        </tbody>
      </PaginatedTable>
    </section>
    {draft && <UserDialog draft={draft} editing={editing} busy={busy} error={formError}
      onChange={setDraft} onSubmit={save} onClose={() => { setDraft(null); setFormError(""); }} />}
  </TableWorkspace>;
}
