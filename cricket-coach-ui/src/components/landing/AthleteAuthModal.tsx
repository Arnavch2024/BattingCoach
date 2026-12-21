"use client";

import React from "react";
import { X } from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { Button } from "@/components/ui/button";

interface AthleteAuthModalProps {
  isOpen: boolean;
  onClose: () => void;
  onGoogleSignIn: () => void;
  onEmailSubmit: (e: React.FormEvent) => void;
  authName: string;
  onNameChange: (v: string) => void;
  authEmail: string;
  onEmailChange: (v: string) => void;
  authStance: "Right-Hand Batter" | "Left-Hand Batter";
  onStanceChange: (v: "Right-Hand Batter" | "Left-Hand Batter") => void;
  isSubmitting: boolean;
}

// Unverified name/email login is for local development only; production
// sign-in is Google (verified by the backend).
const SHOW_DEV_EMAIL_LOGIN = process.env.NODE_ENV !== "production";

export function AthleteAuthModal({
  isOpen,
  onClose,
  onGoogleSignIn,
  onEmailSubmit,
  authName,
  onNameChange,
  authEmail,
  onEmailChange,
  authStance,
  onStanceChange,
  isSubmitting,
}: AthleteAuthModalProps) {
  return (
    <AnimatePresence>
      {isOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-4">
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="absolute inset-0 bg-black/60 dark:bg-black/85 backdrop-blur-md"
          />

          {/* Modal Card */}
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 15 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: 15 }}
            className="relative w-full max-w-md max-h-[92vh] overflow-y-auto bg-white dark:bg-zinc-950 border border-slate-200 dark:border-zinc-800 rounded-2xl p-5 sm:p-7 shadow-2xl z-10 space-y-5 sm:space-y-6 transition-colors my-auto"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <img
                  src="/bat-icon.jpg"
                  alt="Logo"
                  className="h-8 w-8 rounded-lg object-cover border border-emerald-500/40 shadow-sm"
                />
                <div>
                  <h3 className="font-bold text-base text-slate-900 dark:text-white">Athlete Portal</h3>
                  <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                    Sign in to sync your batting reps & stats
                  </p>
                </div>
              </div>
              <button
                onClick={onClose}
                className="p-1.5 rounded-lg text-slate-400 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-white hover:bg-slate-100 dark:hover:bg-zinc-800 transition-colors cursor-pointer"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* Direct Google Gmail Sign In Button */}
            <div className="space-y-3">
              <div id="googleOfficialButton" className="flex justify-center w-full min-h-[40px]" />

              <button
                type="button"
                onClick={onGoogleSignIn}
                disabled={isSubmitting}
                className="w-full flex items-center justify-center gap-3 px-4 py-2.5 rounded-xl bg-slate-100 dark:bg-white text-slate-900 dark:text-zinc-900 hover:bg-slate-200 dark:hover:bg-zinc-100 font-bold text-xs transition-all shadow-sm active:scale-[0.99] cursor-pointer"
              >
                <svg className="h-4 w-4 shrink-0" viewBox="0 0 24 24">
                  <path
                    fill="#4285F4"
                    d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"
                  />
                  <path
                    fill="#34A853"
                    d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"
                  />
                  <path
                    fill="#FBBC05"
                    d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.06H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.94l2.85-2.22.81-.63z"
                  />
                  <path
                    fill="#EA4335"
                    d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.06l3.66 2.84c.87-2.6 3.3-4.52 6.16-4.52z"
                  />
                </svg>
                <span>1-Click Google Sign In</span>
              </button>

              {SHOW_DEV_EMAIL_LOGIN && (
              <div className="relative flex items-center justify-center my-3">
                <div className="border-t border-slate-200 dark:border-zinc-800 w-full" />
                <span className="bg-white dark:bg-zinc-950 px-3 text-[10px] text-slate-400 dark:text-zinc-500 uppercase tracking-widest font-bold">
                  Or Athlete Email
                </span>
                <div className="border-t border-slate-200 dark:border-zinc-800 w-full" />
              </div>
              )}
            </div>

            {/* Email Form */}
            <form onSubmit={onEmailSubmit} className="space-y-3">
              {SHOW_DEV_EMAIL_LOGIN && (
              <>
              <div>
                <label className="text-[11px] font-semibold text-slate-700 dark:text-zinc-300 block mb-1">
                  Athlete Name
                </label>
                <input
                  type="text"
                  value={authName}
                  onChange={(e) => onNameChange(e.target.value)}
                  placeholder="e.g. Virat Kohli"
                  required
                  className="w-full h-9 px-3 rounded-lg bg-slate-50 dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-xs text-slate-900 dark:text-zinc-100 focus:outline-none focus:border-emerald-500 transition-colors"
                />
              </div>

              <div>
                <label className="text-[11px] font-semibold text-slate-700 dark:text-zinc-300 block mb-1">
                  Email Address
                </label>
                <input
                  type="email"
                  value={authEmail}
                  onChange={(e) => onEmailChange(e.target.value)}
                  placeholder="athlete@cricketcoach.ai"
                  required
                  className="w-full h-9 px-3 rounded-lg bg-slate-50 dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-xs text-slate-900 dark:text-zinc-100 focus:outline-none focus:border-emerald-500 transition-colors"
                />
              </div>
              </>
              )}

              <div>
                <label className="text-[11px] font-semibold text-slate-700 dark:text-zinc-300 block mb-1">
                  Batting Stance
                </label>
                <select
                  value={authStance}
                  onChange={(e: any) => onStanceChange(e.target.value)}
                  className="w-full h-9 px-3 rounded-lg bg-zinc-900 border border-zinc-800 text-xs text-zinc-100 focus:outline-none focus:border-emerald-500"
                >
                  <option value="Right-Hand Batter">Right-Hand Batter</option>
                  <option value="Left-Hand Batter">Left-Hand Batter</option>
                </select>
              </div>

              {SHOW_DEV_EMAIL_LOGIN && (
              <Button
                type="submit"
                disabled={isSubmitting}
                className="w-full h-10 mt-2 bg-emerald-500 hover:bg-emerald-600 text-white text-xs font-bold"
              >
                {isSubmitting ? "Signing In..." : "Save Athlete Profile & Enter"}
              </Button>
              )}
            </form>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
