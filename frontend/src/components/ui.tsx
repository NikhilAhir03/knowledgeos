"use client";

import { useId, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode } from "react";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "outline" | "quiet" | "danger";
};

const BUTTON_STYLES = {
  primary: "bg-ink text-sheet hover:bg-[#0e1738]",
  outline: "border border-ink text-ink hover:bg-wash",
  quiet: "text-ink-soft hover:bg-wash hover:text-ink",
  danger: "border border-failed text-failed hover:bg-failed hover:text-sheet",
};

export function Button({ variant = "primary", className = "", ...props }: ButtonProps) {
  return (
    <button
      {...props}
      className={`inline-flex items-center justify-center rounded-md px-3.5 py-2 text-sm font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${BUTTON_STYLES[variant]} ${className}`}
    />
  );
}

type FieldProps = InputHTMLAttributes<HTMLInputElement> & { label: string; hint?: string };

export function Field({ label, hint, ...props }: FieldProps) {
  // Generated, not derived from the field name: Next.js keeps pages you navigate away
  // from in the document (hidden), so two forms with an "email" field can coexist.
  const inputId = useId();
  return (
    <div>
      <label htmlFor={inputId} className="block text-sm font-semibold">
        {label}
      </label>
      <input
        id={inputId}
        {...props}
        className="mt-1.5 block w-full rounded-md border border-rule bg-sheet px-3 py-2 text-base placeholder:text-ink-soft/60 focus:border-ink"
        aria-describedby={hint ? `${inputId}-hint` : undefined}
      />
      {hint && (
        <p id={`${inputId}-hint`} className="mt-1.5 text-xs text-ink-soft">
          {hint}
        </p>
      )}
    </div>
  );
}

export function ErrorNote({ children }: { children: ReactNode }) {
  if (!children) return null;
  return (
    <p role="alert" className="border-l-2 border-failed pl-3 text-sm text-failed">
      {children}
    </p>
  );
}

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="mb-8">
      <h1 className="text-2xl font-bold tracking-tight">{title}</h1>
      {children && <p className="mt-2 max-w-[62ch] text-ink-soft">{children}</p>}
    </header>
  );
}
