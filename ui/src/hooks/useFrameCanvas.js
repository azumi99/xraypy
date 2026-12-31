import { useEffect, useRef, useState } from "react";

/**
 * Draw the JPEG frames of a WebSocket onto a canvas without re-rendering React per frame.
 * The server sends the next frame only after "ok", so a busy browser skips frames instead of queueing them.
 * Returns [canvas ref, a frame is showing, the server refused or could not be reached].
 */
export function useFrameCanvas(path, onSize) {
  const canvas = useRef(null);
  const sizeListener = useRef(onSize);
  sizeListener.current = onSize;
  const [online, setOnline] = useState(false);
  const [refused, setRefused] = useState(false);

  useEffect(() => {
    const element = canvas.current;
    const context = element.getContext("2d");
    let active = true;
    let socket;
    let retry;
    let watchdog;

    function offline() {
      clearTimeout(watchdog);
      context.clearRect(0, 0, element.width, element.height);
      setOnline(false);
    }

    function connect() {
      const url = new URL(path, window.location.href);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      const current = new WebSocket(url);
      socket = current;
      current.binaryType = "arraybuffer";
      let opened = false;
      current.onopen = () => { opened = true; setRefused(false); };
      current.onmessage = async ({ data }) => {
        try {
          if (!data.byteLength) {
            offline();
          } else {
            const bitmap = await createImageBitmap(new Blob([data], { type: "image/jpeg" }));
            try {
              if (!active || socket !== current || current.readyState !== WebSocket.OPEN) return;
              if (element.width !== bitmap.width || element.height !== bitmap.height) {
                element.width = bitmap.width;
                element.height = bitmap.height;
                sizeListener.current?.(bitmap.width, bitmap.height);
              }
              context.drawImage(bitmap, 0, 0);
              clearTimeout(watchdog);
              watchdog = setTimeout(offline, 10000);
              setOnline(true);
            } finally {
              bitmap.close();
            }
          }
          if (current.readyState === WebSocket.OPEN) current.send("ok");
        } catch {
          current.close();
        }
      };
      current.onclose = () => {
        if (!active) return;
        if (!opened) setRefused(true);
        retry = setTimeout(connect, 2000);
      };
    }

    connect();
    return () => {
      active = false;
      clearTimeout(retry);
      clearTimeout(watchdog);
      socket.close();
    };
  }, [path]);

  return [canvas, online, refused];
}
