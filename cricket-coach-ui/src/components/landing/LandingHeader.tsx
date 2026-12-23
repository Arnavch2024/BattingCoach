"use client";

import React from "react";
import Link from "next/link";
import { ArrowRight, Calendar, LogOut } from "lucide-react";
import { motion } from "framer-motion";
import { ThemeToggle } from "@/components/ThemeToggle";
import { cn } from "@/lib/utils";
import { UserProfile } from "@/types/landing";

interface LandingHeaderProps {
  userProfile: UserProfile | null;
  onOpenSignIn: () => void;
  onOpenCalendar: () => void;
  onSignOut: () => void;
}

const NAV = [
  { id: "hero", label: "Overview" },
  { id: "demo-preview", label: "How it works" },
  { id: "modules", label: "Shots" },
] as const;

const iconBtn =
  "inline-flex items-center justify-center h-9 w-9 rounded-full text-slate-600 hover:bg-slate-900/5 hover:text-slate-900 dark:text-zinc-300 dark:hover:bg-white/10 dark:hover:text-white transition-colors cursor-pointer";

export function LandingHeader({
  userProfile,
  onOpenSignIn,
  onOpenCalendar,
  onSignOut,
}: LandingHeaderProps) {
  const [active, setActive] = React.useState<string>("hero");
  const [scrolled, setScrolled] = React.useState(false);

  // Highlight the section currently in view, and firm up the bar once the page moves.
  React.useEffect(() => {
    const onScroll = () => {
      setScrolled(window.scrollY > 12);
      const line = window.innerHeight * 0.35;
      let current: string = NAV[0].id;
      for (const { id } of NAV) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= line) current = id;
      }
      setActive(current);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  return (
    <header className="fixed top-0 inset-x-0 z-50 px-3 sm:px-6 pt-3 sm:pt-4 pointer-events-none">
      <div
        className={cn(
          "pointer-events-auto mx-auto flex h-14 max-w-5xl items-center justify-between gap-2 rounded-full pl-3 pr-2 sm:pl-4",
          "border backdrop-blur-xl transition-all duration-300",
          scrolled
            ? "bg-white/80 dark:bg-zinc-950/75 border-slate-200/80 dark:border-white/10 shadow-lg shadow-slate-900/10 dark:shadow-black/40"
            : "bg-white/55 dark:bg-zinc-950/45 border-white/60 dark:border-white/10 shadow-sm"
        )}
      >
        {/* Brand */}
        <Link href="/" className="group flex items-center gap-2.5 shrink-0" aria-label="BatCoach home">
          <span className="relative">
            <img
              src="/bat-icon.jpg"
              alt=""
              className="h-8 w-8 rounded-full object-cover ring-2 ring-emerald-500/70 group-hover:ring-emerald-400 transition-all group-hover:rotate-[-8deg]"
            />
            <span className="absolute -bottom-0.5 -right-0.5 h-2.5 w-2.5 rounded-full bg-emerald-500 ring-2 ring-white dark:ring-zinc-950" />
          </span>
          <span className="font-extrabold text-[15px] tracking-tight text-slate-900 dark:text-white">
            BatCoach<span className="text-emerald-500">.</span>
          </span>
        </Link>

        {/* Section nav with a sliding highlight */}
        <nav className="hidden md:flex items-center gap-0.5 rounded-full bg-slate-900/[0.04] dark:bg-white/[0.06] p-1">
          {NAV.map(({ id, label }) => (
            <a
              key={id}
              href={`#${id}`}
              className={cn(
                "relative px-3.5 py-1.5 rounded-full text-[13px] font-medium transition-colors",
                active === id
                  ? "text-slate-900 dark:text-white"
                  : "text-slate-500 hover:text-slate-900 dark:text-zinc-400 dark:hover:text-white"
              )}
            >
              {active === id && (
                <motion.span
                  layoutId="nav-active"
                  className="absolute inset-0 rounded-full bg-white dark:bg-zinc-800 shadow-sm ring-1 ring-slate-900/5 dark:ring-white/10"
                  transition={{ type: "spring", stiffness: 420, damping: 34 }}
                />
              )}
              <span className="relative">{label}</span>
            </a>
          ))}
        </nav>

        {/* Actions */}
        <div className="flex items-center gap-1 sm:gap-1.5">
          <ThemeToggle />

          <button onClick={onOpenCalendar} title="Training plan" aria-label="Training plan" className={iconBtn}>
            <Calendar className="h-4 w-4" />
          </button>

          {userProfile ? (
            <div className="flex items-center gap-2 rounded-full bg-slate-900/[0.04] dark:bg-white/[0.06] p-1 pr-2 sm:pr-3">
              <div className="h-7 w-7 rounded-full bg-gradient-to-br from-emerald-500 to-teal-600 flex items-center justify-center font-bold text-white text-[11px] shrink-0">
                {userProfile.name.slice(0, 2).toUpperCase()}
              </div>
              <div className="text-left hidden sm:block leading-tight">
                <div className="text-xs font-semibold text-slate-900 dark:text-zinc-100 truncate max-w-[90px]">
                  {userProfile.name}
                </div>
                <div className="text-[10px] text-slate-500 dark:text-zinc-500 truncate max-w-[90px]">
                  {userProfile.stance}
                </div>
              </div>
              <button
                onClick={onSignOut}
                title="Sign out"
                aria-label="Sign out"
                className="text-slate-400 hover:text-red-500 dark:text-zinc-500 dark:hover:text-red-400 transition-colors cursor-pointer"
              >
                <LogOut className="h-3.5 w-3.5" />
              </button>
            </div>
          ) : (
            <button
              onClick={onOpenSignIn}
              className="inline-flex items-center h-9 px-3 rounded-full text-[13px] font-medium text-slate-700 hover:bg-slate-900/5 dark:text-zinc-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              Sign in
            </button>
          )}

          <Link
            href="/coach"
            className="group relative inline-flex items-center gap-1.5 h-10 pl-4 pr-3.5 rounded-full text-[13px] font-bold text-white bg-emerald-600 hover:bg-emerald-500 shadow-md shadow-emerald-600/30 hover:shadow-lg hover:shadow-emerald-500/40 active:scale-[0.97] transition-all"
          >
            Start batting
            <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
          </Link>
        </div>
      </div>
    </header>
  );
}
