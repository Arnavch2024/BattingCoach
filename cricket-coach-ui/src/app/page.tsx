"use client";

import React, { useState, useEffect, useMemo } from "react";
import posthog from "posthog-js";
import { CricketScrollAnimation } from "@/components/CricketScrollAnimation";
import { TrainingCalendarModal } from "@/components/TrainingCalendarModal";
import { LandingHeader } from "@/components/landing/LandingHeader";
import { HeroSection } from "@/components/landing/HeroSection";
import { ArchitectureSection } from "@/components/landing/ArchitectureSection";
import { StrokeDirectorySection } from "@/components/landing/StrokeDirectorySection";
import { AthleteAuthModal } from "@/components/landing/AthleteAuthModal";
import { LandingFooter } from "@/components/landing/LandingFooter";
import { API_BASE_URL, SESSION_STORAGE_KEY, authHeaders } from "@/lib/api-config";
import { HERO_SLIDES, SHOT_MODULES, UserProfile } from "@/types/landing";
import { trackSignedOut } from "@/lib/analytics";

const GOOGLE_CLIENT_ID = process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID || "";

export default function HomePage() {
  const [currentSlide, setCurrentSlide] = useState(0);
  const [isSignInOpen, setIsSignInOpen] = useState(false);
  const [isCalendarOpen, setIsCalendarOpen] = useState(false);
  const [userProfile, setUserProfile] = useState<UserProfile | null>(null);
  const [selectedShotCategory, setSelectedShotCategory] = useState<string>("All");

  // Form State
  const [authEmail, setAuthEmail] = useState("");
  const [authName, setAuthName] = useState("");
  const [authStance, setAuthStance] = useState<"Right-Hand Batter" | "Left-Hand Batter">("Right-Hand Batter");
  const [isSubmitting, setIsSubmitting] = useState(false);

  // Load user from localStorage
  useEffect(() => {
    try {
      const stored = localStorage.getItem("batcoach_user");
      if (stored) {
        const hasSession = !!localStorage.getItem(SESSION_STORAGE_KEY);
        if (hasSession || process.env.NODE_ENV !== "production") {
          setUserProfile(JSON.parse(stored));
        } else {
          localStorage.removeItem("batcoach_user");
        }
      }
    } catch (e) {
      console.error(e);
    }
  }, []);

  // Background Slider Auto-cycle
  useEffect(() => {
    const timer = setInterval(() => {
      setCurrentSlide((prev) => (prev + 1) % HERO_SLIDES.length);
    }, 7000);
    return () => clearInterval(timer);
  }, []);

  const syncUserToSupabase = async (user: UserProfile) => {
    try {
      const res = await fetch(`${API_BASE_URL}/api/athlete/sync`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(user.email),
        },
        body: JSON.stringify({
          email: user.email,
          name: user.name,
          stance: user.stance,
          experience_level: "Club Cricketer",
        }),
      });
      if (!res.ok) {
        console.warn(`Supabase sync HTTP ${res.status}, profile retained locally.`);
        return;
      }
      const json = await res.json();
      if (json?.athlete?.id && posthog.__loaded) {
        posthog.identify(String(json.athlete.id), {
          email: user.email,
          name: user.name,
          stance: user.stance,
        });
      }
    } catch {
      console.warn("Supabase sync notice: Backend offline or unreachable, profile retained locally.");
    }
  };

  // The Google ID token is verified by the backend, which returns a signed
  // session token. The profile shown in the UI comes from that verified answer.
  const handleCredentialResponse = async (response: any) => {
    if (!response?.credential) return;
    try {
      const res = await fetch(`${API_BASE_URL}/api/auth/google`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ credential: response.credential, stance: authStance }),
      });
      const json = await res.json();
      if (!res.ok || !json?.token) {
        console.error("Sign-in rejected by server:", json?.detail || res.status);
        return;
      }
      const googleUser: UserProfile = {
        name: json.athlete.name,
        email: json.athlete.email,
        avatar: json.athlete.avatar || undefined,
        provider: "google",
        stance: json.athlete.stance,
      };
      // id is null when the backend has no database; the visitor then stays anonymous.
      if (json.athlete.id && posthog.__loaded) {
        posthog.identify(json.athlete.id, {
          email: googleUser.email,
          name: googleUser.name,
          stance: googleUser.stance,
        });
      }
      localStorage.setItem(SESSION_STORAGE_KEY, json.token);
      localStorage.setItem("batcoach_user", JSON.stringify(googleUser));
      setUserProfile(googleUser);
      setIsSignInOpen(false);
    } catch {
      console.error("Sign-in failed: backend unreachable.");
    }
  };

  // Initialize Google GSI Button
  useEffect(() => {
    if (typeof window !== "undefined" && (window as any).google && isSignInOpen) {
      try {
        (window as any).google.accounts.id.initialize({
          client_id: GOOGLE_CLIENT_ID,
          callback: handleCredentialResponse,
        });
        const btnContainer = document.getElementById("googleOfficialButton");
        if (btnContainer) {
          btnContainer.innerHTML = "";
          (window as any).google.accounts.id.renderButton(btnContainer, {
            theme: "outline",
            size: "large",
            shape: "rectangular",
            width: 320,
            text: "continue_with",
          });
        }
      } catch (err) {
        console.error("Google Sign-In initialization:", err);
      }
    }
  }, [isSignInOpen, authStance]);

  // The custom button must not mint a profile from typed text: only a Google
  // credential (handled in handleCredentialResponse) counts as Google sign-in.
  const handleGoogleSignIn = () => {
    const google = (window as any).google;
    if (google?.accounts?.id) {
      google.accounts.id.prompt();
    } else {
      console.warn("Google Sign-In is not loaded yet.");
    }
  };

  const handleEmailAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    // Unverified email login exists for local development only (the backend
    // must be started with ALLOW_INSECURE_EMAIL_AUTH=1 to accept it).
    if (process.env.NODE_ENV === "production") return;
    const email = authEmail.trim().toLowerCase();
    if (!email.includes("@")) return;
    setIsSubmitting(true);
    const emailUser: UserProfile = {
      name: authName.trim() || (authEmail.split("@")[0].toUpperCase() || "Athlete"),
      email,
      provider: "email",
      stance: authStance,
    };
    setUserProfile(emailUser);
    localStorage.setItem("batcoach_user", JSON.stringify(emailUser));
    await syncUserToSupabase(emailUser);
    setIsSubmitting(false);
    setIsSignInOpen(false);
  };

  const handleSignOut = () => {
    trackSignedOut();
    if (posthog.__loaded) posthog.reset();
    setUserProfile(null);
    localStorage.removeItem("batcoach_user");
    localStorage.removeItem(SESSION_STORAGE_KEY);
  };

  const filteredShots = useMemo(() => {
    if (selectedShotCategory === "All") return SHOT_MODULES;
    return SHOT_MODULES.filter((s) => s.category === selectedShotCategory);
  }, [selectedShotCategory]);

  return (
    <div className="min-h-screen w-full bg-slate-50 text-slate-900 dark:bg-[#09090b] dark:text-zinc-100 flex flex-col font-sans transition-colors duration-200 selection:bg-emerald-500/20 selection:text-emerald-700 dark:selection:text-emerald-300 relative">
      {/* Kinetic Cricket Bat & Dropping Ball Scroll Animation */}
      <CricketScrollAnimation />

      {/* Navigation Header */}
      <LandingHeader
        userProfile={userProfile}
        onOpenSignIn={() => setIsSignInOpen(true)}
        onOpenCalendar={() => setIsCalendarOpen(true)}
        onSignOut={handleSignOut}
      />

      {/* Hero Section with Dynamic Slider */}
      <HeroSection
        slides={HERO_SLIDES}
        currentSlide={currentSlide}
        onSelectSlide={setCurrentSlide}
        onPrevSlide={() => setCurrentSlide((prev) => (prev - 1 + HERO_SLIDES.length) % HERO_SLIDES.length)}
        onNextSlide={() => setCurrentSlide((prev) => (prev + 1) % HERO_SLIDES.length)}
        onOpenCalendar={() => setIsCalendarOpen(true)}
        onOpenSignIn={() => setIsSignInOpen(true)}
      />

      {/* Biomechanics Engine & Technical Architecture */}
      <ArchitectureSection />

      {/* Supported Stroke Syllabus */}
      <StrokeDirectorySection
        shots={filteredShots}
        selectedCategory={selectedShotCategory}
        onSelectCategory={setSelectedShotCategory}
      />

      {/* Footer */}
      <LandingFooter />

      {/* Athlete Sign In Modal */}
      <AthleteAuthModal
        isOpen={isSignInOpen}
        onClose={() => setIsSignInOpen(false)}
        onGoogleSignIn={handleGoogleSignIn}
        onEmailSubmit={handleEmailAuthSubmit}
        authName={authName}
        onNameChange={setAuthName}
        authEmail={authEmail}
        onEmailChange={setAuthEmail}
        authStance={authStance}
        onStanceChange={setAuthStance}
        isSubmitting={isSubmitting}
      />

      {/* Athlete Training Calendar Modal */}
      <TrainingCalendarModal
        isOpen={isCalendarOpen}
        onClose={() => setIsCalendarOpen(false)}
        userEmail={userProfile?.email}
        userName={userProfile?.name}
        onLaunchShot={(shotId) => {
          window.location.href = `/coach?shot=${shotId}`;
        }}
      />
    </div>
  );
}
