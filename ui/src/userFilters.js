export const ROLE_LABELS = {
  admin: "Admin global", operator: "Operator", bc: "Bea Cukai", label_print: "Print Label", general_label_print: "Print Label Umum", multiple_warehouse: "Multi Warehouse",
};
export const EMPTY_USER_FILTERS = { email: "", role: "", warehouse: "", status: "" };

export function userWarehouses(user) {
  return user.role === "admin" || user.warehouses?.length > 1 || user.access === "all" ? ["cas", "bgd"] : [user.access];
}

export function filterUsers(users, { email = "", role = "", warehouse = "", status = "" }) {
  const query = email.trim().toLowerCase();
  return users.filter((user) => (!query || user.email.toLowerCase().includes(query) || user.pjt_code?.toLowerCase().includes(query))
    && (!role || user.role === role)
    && (!warehouse || userWarehouses(user).includes(warehouse))
    && (!status || (status === "active") === Boolean(user.active)));
}
