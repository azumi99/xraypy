import SettingsSection from "./SettingsSection";

export default function ApiDocsSettings() {
  return (
    <SettingsSection title="Dokumentasi API" description="Daftar dan uji coba endpoint aplikasi. Percobaan memakai data asli. Hanya akun admin yang bisa membukanya.">
      <div className="mt-3"><a className="btn-clay inline-block no-underline" href="/docs" target="_blank" rel="noreferrer">Buka dokumentasi API</a></div>
    </SettingsSection>
  );
}
