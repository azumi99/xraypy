import { useEffect, useState } from "react";
import QRCode from "qrcode";
import SettingsSection from "./SettingsSection";
import TableActionButton from "./TableActionButton";

export default function MfaSettings({ email, usesMobile }) {
  const [enabled, setEnabled] = useState(null);
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState(null);
  const [recovery, setRecovery] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/auth/mfa", { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error("Status MFA gagal dimuat.");
        return response.json();
      })
      .then((data) => setEnabled(data.enabled))
      .catch((cause) => {
        if (!controller.signal.aborted) setError(cause.message);
      });
    return () => controller.abort();
  }, []);

  async function submit(event) {
    event.preventDefault();
    setError("");
    setBusy(true);
    const action = setup ? "enable" : enabled ? "disable" : "setup";
    const body = setup ? { enrollment: setup.enrollment, code } : { current_password: password, code };
    try {
      const response = await fetch(`/api/auth/mfa/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Periksa kembali isian.");
      if (action === "setup") {
        setSetup({ ...data, qr: await QRCode.toDataURL(data.uri, { width: 192 }) });
      } else {
        setSetup(null);
        setEnabled(data.enabled);
        setRecovery(data.recovery_codes ?? []);
      }
      setPassword("");
      setCode("");
    } catch (cause) {
      setError(cause.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <SettingsSection title="Keamanan Akun"
      description="Gunakan kode Authenticator sebagai langkah kedua saat login."
      status={enabled !== null && <span className="text-sm font-bold">{enabled ? "MFA aktif" : "MFA nonaktif"}</span>}>
      {error && <p className="text-sm text-bad" role="alert">{error}</p>}
      {recovery.length > 0 ? (
        <div className="grid gap-3">
          <h4 className="font-bold">Kode pemulihan</h4>
          <p className="text-sm">Simpan kode ini di tempat aman. Setiap kode hanya bisa digunakan sekali dan daftar ini hanya ditampilkan sekarang.</p>
          <ul className="grid gap-2 sm:grid-cols-2">
            {recovery.map((item) => <li key={item}><code>{item}</code></li>)}
          </ul>
          <div><TableActionButton onClick={() => setRecovery([])}>Selesai</TableActionButton></div>
        </div>
      ) : enabled !== null && (
        <form className="grid gap-3" onSubmit={submit}>
          {usesMobile && !enabled && !setup && <p className="text-sm">Setelah MFA aktif, akun {email} masuk melalui web. Login aplikasi Android untuk akun ini memerlukan dukungan MFA di aplikasi.</p>}
          {setup ? (
            <div className="grid gap-2">
              <p className="text-sm">Pindai QR di aplikasi Authenticator atau masukkan kunci secara manual.</p>
              <img src={setup.qr} width="192" height="192" alt="QR pengaturan Authenticator" />
              <code className="break-all">{setup.secret}</code>
            </div>
          ) : (
            <label className="text-xs font-bold">Password saat ini
              <input className="field mt-1" type="password" autoComplete="current-password"
                value={password} maxLength={128} required onChange={(event) => setPassword(event.target.value)} />
            </label>
          )}
          {(enabled || setup) && (
            <label className="text-xs font-bold">{setup ? "Kode Authenticator 6 digit" : "Kode Authenticator atau pemulihan"}
              <input className="field mt-1" value={code} required minLength={6} maxLength={setup ? 6 : 64}
                pattern={setup ? "[0-9]{6}" : undefined} inputMode={setup ? "numeric" : "text"}
                autoComplete="one-time-code" onChange={(event) => setCode(event.target.value)} />
            </label>
          )}
          <div className="flex flex-wrap gap-2">
            <TableActionButton primary type="submit" disabled={busy}>
              {busy ? "Memproses…" : setup ? "Verifikasi dan Aktifkan" : enabled ? "Nonaktifkan MFA" : "Aktifkan MFA"}
            </TableActionButton>
            {setup && <TableActionButton disabled={busy} onClick={() => {
              setSetup(null);
              setCode("");
              setError("");
            }}>Batal</TableActionButton>}
          </div>
        </form>
      )}
    </SettingsSection>
  );
}
