import type { ButtonHTMLAttributes, ReactNode } from "react";

type Variant = "primary" | "secondary" | "danger" | "ghost";

const VARIANTS: Record<Variant, string> = {
  primary: "bg-green-700 text-white hover:bg-green-800 disabled:bg-green-700/50",
  secondary: "bg-white text-green-800 border-2 border-green-700 hover:bg-green-50",
  danger: "bg-red-700 text-white hover:bg-red-800",
  ghost: "bg-transparent text-green-800 hover:bg-green-50",
};

interface Props extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  icon?: ReactNode;
  wide?: boolean;
}

// Every control is at least 48 px tall and pairs an icon with a word (design v3, F1, F8).
export function Button({ variant = "primary", icon, wide, className = "", children, ...rest }: Props) {
  return (
    <button
      type="button"
      className={`inline-flex min-h-12 items-center justify-center gap-2 rounded-2xl px-5 text-lg font-semibold
        focus-visible:outline-4 focus-visible:outline-offset-2 focus-visible:outline-green-600
        disabled:cursor-not-allowed ${VARIANTS[variant]} ${wide ? "w-full" : ""} ${className}`}
      {...rest}
    >
      {icon && <span aria-hidden="true">{icon}</span>}
      {children}
    </button>
  );
}
