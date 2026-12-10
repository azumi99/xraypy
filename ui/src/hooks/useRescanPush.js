import { useCallback, useEffect, useRef, useState } from "react";
import api from "../api";

const sdk = "https://www.gstatic.com/firebasejs/11.10.0";
const scope = "/fcm-push/";

async function activeRegistration(url, signal) {
  await navigator.serviceWorker.register(url, { scope });
  const deadline = Date.now() + 10000;
  while (!signal.aborted && Date.now() < deadline) {
    const registration = await navigator.serviceWorker.getRegistration(scope);
    if (registration?.active?.state === "activated") return registration;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error("Service worker push belum aktif.");
}

async function connect(config, onPush, signal) {
  const [firebase, messagingSdk] = await Promise.all([
    import(/* @vite-ignore */ `${sdk}/firebase-app.js`),
    import(/* @vite-ignore */ `${sdk}/firebase-messaging.js`),
  ]);
  if (!await messagingSdk.isSupported()) throw new Error("Browser ini belum mendukung push notification.");
  const app = firebase.getApps().find((item) => item.name === "xray-notifications")
    ?? firebase.initializeApp(config.firebase, "xray-notifications");
  const messaging = messagingSdk.getMessaging(app);
  const query = new URLSearchParams(config.firebase);
  const registration = await activeRegistration(`/firebase-messaging-sw.js?${query}`, signal);
  const token = await messagingSdk.getToken(messaging, {
    vapidKey: config.vapidKey,
    serviceWorkerRegistration: registration,
  });
  if (signal.aborted) return;
  if (!token) throw new Error("Firebase belum memberikan token push.");
  const response = await fetch("/api/notifications/device", {
    method: "PUT", signal, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, platform: "web" }),
  });
  if (!response.ok) throw new Error("Perangkat gagal terdaftar untuk push notification.");
  if (signal.aborted) return;
  return messagingSdk.onMessage(messaging, ({ data }) => onPush(data));
}

export default function useRescanPush(enabled, user, onPush) {
  const [config, setConfig] = useState(null);
  const [status, setStatus] = useState("");
  const [permission, setPermission] = useState(() => globalThis.Notification?.permission);
  const cleanup = useRef(null);
  const available = enabled && config?.web && permission && window.isSecureContext && "serviceWorker" in navigator;
  const access = user.access;
  const email = user.email;

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    api("/notifications/config", { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setConfig(result); })
      .catch(() => {});
    return () => controller.abort();
  }, [enabled, access, email]);

  useEffect(() => {
    if (!available || permission !== "granted") return;
    const controller = new AbortController();
    setStatus("connecting");
    connect(config, onPush, controller.signal).then((unsubscribe) => {
      if (controller.signal.aborted) {
        unsubscribe?.();
        return;
      }
      cleanup.current = unsubscribe;
      setStatus("ready");
    }).catch((error) => {
      if (!controller.signal.aborted) {
        console.warn("Pendaftaran push Xray gagal", error?.code || error?.message);
        setStatus("error");
      }
    });
    return () => {
      controller.abort();
      cleanup.current?.();
      cleanup.current = null;
    };
  }, [available, config, email, access, permission, onPush]);

  const requestPermission = useCallback(async () => {
    if (!available) return;
    setPermission(await Notification.requestPermission());
  }, [available]);
  return { available, permission, requestPermission, status };
}
