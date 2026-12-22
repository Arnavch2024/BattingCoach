import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

// Joint angles are reported as 0 / null when the joint is not visible; show a dash then.
export function fmtAngle(angle: number | null | undefined): string {
  return angle && angle > 0 ? `${angle.toFixed(0)}°` : "--";
}
