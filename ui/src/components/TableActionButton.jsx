export default function TableActionButton({ primary = false, type = "button", ...props }) {
  return <button {...props} type={type} className={primary ? "btn-clay" : "btn-ghost"} />;
}
