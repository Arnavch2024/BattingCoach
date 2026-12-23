"use client";

import React from "react";
import Link from "next/link";
import { LogOut, Calendar } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ThemeToggle } from "@/components/ThemeToggle";
import { UserProfile } from "@/types/landing";

interface LandingHeaderProps {
  userProfile: UserProfile | null;
  onOpenSignIn: () => void;
  onOpenCalendar: () => void;
  onSignOut: () => void;
}

export function LandingHeader({
  userProfile,
  onOpenSignIn,
  onOpenCalendar,
  onSignOut,
}: LandingHeaderProps) {
  return (
    <header className="fixed top-0 inset-x-0 h-14 sm:h-16 bg-white/85 dark:bg-zinc-950/85 backdrop-blur-xl border-b border-slate-200/90 dark:border-zinc-800/80 z-50 px-3 sm:px-6 lg:px-12 flex items-center justify-between transition-colors">
      <Link href="/" className="flex items-center gap-2.5 shrink-0" aria-label="BatCoach home">
        <img
          src="/bat-icon.jpg"
          alt=""
          className="h-8 w-8 rounded-lg object-cover shrink-0"
        />
        <span className="font-extrabold text-[15px] sm:text-base tracking-tight text-slate-900 dark:text-white">
          BatCoach<span className="text-emerald-600 dark:text-emerald-400">.</span>
        </span>
      </Link>

      {/* Center Navigation */}
      <nav className="hidden md:flex items-center gap-1 text-[13px] text-slate-600 dark:text-zinc-300 font-medium">
        {[
          ["#hero", "Overview"],
          ["#demo-preview", "How it works"],
          ["#modules", "Shots"],
        ].map(([href, label]) => (
          <a
            key={href}
            href={href}
            className="px-3 py-1.5 rounded-full hover:bg-slate-100 hover:text-slate-900 dark:hover:bg-zinc-800/80 dark:hover:text-white transition-colors"
          >
            {label}
          </a>
        ))}
      </nav>

      {/* Right CTA / Athlete Profile / Theme Toggle */}
      <div className="flex items-center gap-1.5 sm:gap-2.5">
        <ThemeToggle />

        {userProfile ? (
          <div className="flex items-center gap-1.5 sm:gap-2 bg-slate-100/90 dark:bg-zinc-900/90 border border-slate-200 dark:border-zinc-800 rounded-xl p-1 pr-2 sm:pr-3 text-xs transition-colors">
            <div className="h-6 w-6 sm:h-7 sm:w-7 rounded-lg bg-emerald-600 flex items-center justify-center font-bold text-white text-[10px] sm:text-[11px] shadow-sm shrink-0">
              {userProfile.name.slice(0, 2).toUpperCase()}
            </div>
            <div className="text-left hidden sm:block leading-tight">
              <div className="text-xs font-semibold text-slate-900 dark:text-zinc-200 truncate max-w-[90px]">
                {userProfile.name}
              </div>
              <div className="text-[10px] text-slate-500 dark:text-zinc-500 truncate max-w-[90px]">
                {userProfile.stance}
              </div>
            </div>
            <button
              onClick={onSignOut}
              title="Sign Out"
              className="ml-1 sm:ml-2 text-slate-400 hover:text-red-500 dark:text-zinc-500 dark:hover:text-red-400 transition-colors cursor-pointer"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        ) : (
          <button
            onClick={onOpenSignIn}
            className="inline-flex items-center h-9 px-2.5 sm:px-3 rounded-full text-[13px] font-medium text-slate-700 hover:bg-slate-100 dark:text-zinc-200 dark:hover:bg-zinc-800/80 transition-colors cursor-pointer"
          >
            Sign in
          </button>
        )}

        <button
          onClick={onOpenCalendar}
          title="Training plan"
          aria-label="Training plan"
          className="inline-flex items-center justify-center h-9 w-9 rounded-full text-slate-600 hover:bg-slate-100 dark:text-zinc-300 dark:hover:bg-zinc-800/80 transition-colors cursor-pointer"
        >
          <Calendar className="h-4 w-4" />
        </button>

        <Link href="/coach">
          <Button
            size="sm"
            className="font-semibold text-[13px] bg-slate-900 hover:bg-slate-700 text-white dark:bg-emerald-500 dark:hover:bg-emerald-400 dark:text-zinc-950 rounded-full transition-colors h-9 px-4 cursor-pointer"
          >
            Start batting
          </Button>
        </Link>
      </div>
    </header>
  );
}
