import { useEffect, useRef, useState, type ReactNode, type MouseEvent } from "react";
import { ChevronRight, Layers3, LogOut, Menu, Store, X, Feather, type LucideIcon } from "lucide-react";
import { logout, type User } from "./api";

const roles: Record<string, string> = { admin: "管理员", operator: "内容运营", reviewer: "审核员" };
type ShellProps<T extends string> = {
  user: User;
  current: T;
  pages: [T, LucideIcon][];
  mode: string;
  onVisit: (page: T) => void;
  children: ReactNode;
};

/**
 * 呈现内容创作工作室导航与登录身份，并在移动端管理侧栏焦点。
 * @param props ShellProps<T> 包含已授权页面、当前用户、运行模式、切页操作与内容。
 * @returns React 元素，店铺以登录身份为准。
 * @throws 无，退出异常交给会话入口处理。
 */
export default function StudioShell<T extends string>({ user, current, pages, mode, onVisit, children }: ShellProps<T>) {
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const shop = user.shop_id === "shop-a" ? "A 店" : user.shop_id === "shop-b" ? "B 店" : user.shop_id;

  /** 展开移动导航。无参数、返回值或异常。 */
  function showMenu() {
    setOpen(true);
  }

  /** 等待工作区解除 inert 后再归还焦点。无参数、返回值或异常。 */
  function restoreFocus() {
    opener.current?.focus();
  }

  /** 收起抽屉。无参数、返回值或异常。 */
  function closeMenu() {
    setOpen(false);
    requestAnimationFrame(restoreFocus);
  }

  /** 安装键盘和断点监听。无参数，返回清理函数或空值，无异常。 */
  function monitorMenu() {
    if (!open) return;
    const desktop = window.matchMedia("(min-width: 901px)");
    sidebar.current?.querySelector<HTMLButtonElement>('[aria-current="page"]')?.focus();
    /** 处理按键。参数 event 为 KeyboardEvent，返回空，无异常。 */
    function handleKey(event: KeyboardEvent) {
      if (event.key === "Escape") closeMenu();
    }
    /** 切回桌面布局时释放工作区。无参数、返回值或异常。 */
    function resize() {
      if (desktop.matches) setOpen(false);
    }
    document.addEventListener("keydown", handleKey);
    desktop.addEventListener("change", resize);
    /** 释放侧栏监听。无参数、返回值或异常。 */
    return function release() {
      document.removeEventListener("keydown", handleKey);
      desktop.removeEventListener("change", resize);
    };
  }
  useEffect(monitorMenu, [open]);

  /** 选择导航项。参数 event 为按钮鼠标事件，返回空，无异常。 */
  function visit(event: MouseEvent<HTMLButtonElement>) {
    if (open) closeMenu();
    onVisit(event.currentTarget.value as T);
    window.scrollTo(0, 0);
  }

  const links = [];
  for (const [title, Icon] of pages) {
    links.push(<button key={title} className={current === title ? "nav-item active" : "nav-item"}
      aria-current={current === title ? "page" : undefined} value={title} onClick={visit}>
      <Icon />{title}
    </button>);
  }
  return <div className={open ? "app nav-open" : "app"} data-product="studio">
    <aside className="sidebar" id="nav" ref={sidebar}>
      <div className="brand"><span className="brand-mark"><Layers3 /></span>Atlas
        {open && <button className="icon-btn" aria-label="关闭菜单" onClick={closeMenu}><X /></button>}
      </div>
      <div className="product"><Feather /><strong>内容创作工作室</strong></div>
      <nav className="nav" aria-label="工作空间"><div className="nav-label">工作空间</div>{links}</nav>
      <div className="sidebar-footer">
        <span className="avatar">{user.name.slice(0, 1)}</span>
        <div>{user.name}<small>{roles[user.role] ?? user.role}</small></div>
        <button className="icon-btn" title="退出登录" aria-label="退出登录" onClick={logout}><LogOut /></button>
      </div>
    </aside>
    {open && <button className="backdrop" tabIndex={-1} aria-label="收起导航" onClick={closeMenu} />}
    <div className="workspace" inert={open}>
      <header className="topbar">
        <button className="icon-btn menu-toggle" aria-controls="nav" aria-expanded={open}
          aria-label="菜单" ref={opener} onClick={showMenu}><Menu /></button>
        <div className="breadcrumb"><span>内容创作工作室</span><ChevronRight /><strong>{current}</strong></div>
        <div className="top-actions">
          {mode && <span className="badge info">{mode}</span>}
          <span className="shop-label"><Store size={16} />{shop}</span>
        </div>
      </header>
      <main className="content">{children}</main>
    </div>
  </div>;
}
