import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import TableActionButton from "./TableActionButton";

const MIN_ZOOM = 100;
const MAX_ZOOM = 400;
const ZOOM_STEP = 25;

export default function XrayPhotoPreview({ src, alt, onClose }) {
  const dialog = useRef(null);
  const viewport = useRef(null);
  const zoomCenter = useRef(null);
  const drag = useRef(null);
  const titleId = useId();
  const [zoom, setZoom] = useState(MIN_ZOOM);
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    if (!dialog.current.open) dialog.current.showModal();
  }, []);

  useLayoutEffect(() => {
    if (!zoomCenter.current) return;
    const view = viewport.current;
    const { x, y } = zoomCenter.current;
    view.scrollLeft = x * view.scrollWidth - view.clientWidth / 2;
    view.scrollTop = y * view.scrollHeight - view.clientHeight / 2;
    zoomCenter.current = null;
  }, [zoom]);

  function changeZoom(next) {
    const view = viewport.current;
    zoomCenter.current = {
      x: (view.scrollLeft + view.clientWidth / 2) / view.scrollWidth,
      y: (view.scrollTop + view.clientHeight / 2) / view.scrollHeight,
    };
    setZoom(next);
  }

  function startDrag(event) {
    if (zoom === MIN_ZOOM || event.pointerType === "touch" || event.button !== 0) return;
    const view = event.currentTarget;
    view.setPointerCapture(event.pointerId);
    drag.current = {
      id: event.pointerId,
      x: event.clientX + view.scrollLeft,
      y: event.clientY + view.scrollTop,
    };
    setDragging(true);
  }

  function moveDrag(event) {
    if (drag.current?.id !== event.pointerId) return;
    event.currentTarget.scrollLeft = drag.current.x - event.clientX;
    event.currentTarget.scrollTop = drag.current.y - event.clientY;
  }

  function stopDrag(event) {
    if (drag.current?.id !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
  }

  return (
    <dialog ref={dialog} className="xray-photo-preview panel" aria-labelledby={titleId} onClose={onClose}>
      <div className="xray-photo-preview-toolbar">
        <h3 id={titleId}>{alt}</h3>
        <div className="xray-photo-preview-controls" role="group" aria-label="Kontrol preview">
          <TableActionButton aria-label="Perkecil foto" disabled={zoom === MIN_ZOOM}
            onClick={() => changeZoom(zoom - ZOOM_STEP)}>−</TableActionButton>
          <output aria-label="Tingkat zoom">{zoom}%</output>
          <TableActionButton aria-label="Perbesar foto" disabled={zoom === MAX_ZOOM}
            onClick={() => changeZoom(zoom + ZOOM_STEP)}>+</TableActionButton>
          <TableActionButton disabled={zoom === MIN_ZOOM}
            onClick={() => changeZoom(MIN_ZOOM)}>Reset</TableActionButton>
          <TableActionButton onClick={() => dialog.current.close()}>Tutup</TableActionButton>
        </div>
      </div>
      <div ref={viewport} className="xray-photo-preview-viewport" tabIndex={0} role="region"
        aria-label="Foto X-ray. Geser foto setelah diperbesar."
        data-zoomed={zoom > MIN_ZOOM} data-dragging={dragging}
        onPointerDown={startDrag} onPointerMove={moveDrag} onLostPointerCapture={stopDrag}>
        <div className="xray-photo-preview-stage" style={{ width: `${zoom}%`, height: `${zoom}%` }}>
          <img src={src} alt={alt} draggable={false} />
        </div>
      </div>
    </dialog>
  );
}
