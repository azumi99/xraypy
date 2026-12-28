import { useState } from "react";
import TableActionButton from "./TableActionButton";
import SettingsSection from "./SettingsSection";

export default function AccountSettings({ email, onChanged, lockEmail = false }) {
  const [newEmail, setNewEmail] = useState(email);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const response = await fetch("/api/auth/credentials", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: lockEmail ? undefined : newEmail.trim().toLowerCase(),
          current_password: currentPassword,
          new_password: newPassword || null,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Periksa kembali email dan password.");
      onChanged(data.user);
      setNewEmail(data.user.email);
      setCurrentPassword("");
      setNewPassword("");
      setMessage("Pengaturan akun tersimpan. Sesi pada perangkat lain sudah berakhir.");
    } catch (cause) {
      setError(cause.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <SettingsSection title={lockEmail ? "Ganti Password" : "Ganti Email dan Password"}>
      <form className="grid gap-3" onSubmit={save}>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <label className="text-xs font-bold">Email login
            <input className="field mt-1" type="email" autoComplete="username" required maxLength={254}
              value={newEmail} readOnly={lockEmail} onChange={(event) => setNewEmail(event.target.value)} />
          </label>
          <label className="text-xs font-bold">Password saat ini
            <input className="field mt-1" type="password" autoComplete="current-password" required maxLength={128}
              value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} />
          </label>
          <label className="text-xs font-bold">Password baru (opsional)
            <input className="field mt-1" type="password" autoComplete="new-password" minLength={12} maxLength={128}
              value={newPassword} onChange={(event) => setNewPassword(event.target.value)} />
          </label>
        </div>
        {error && <p className="text-bad" role="alert">{error}</p>}
        {message && <p className="text-ok" role="status">{message}</p>}
        <div><TableActionButton primary type="submit"
          disabled={busy || !currentPassword || (newEmail.trim().toLowerCase() === email && !newPassword)}>
          {busy ? "Menyimpan…" : "Simpan Perubahan"}
        </TableActionButton></div>
      </form>
    </SettingsSection>
  );
}
