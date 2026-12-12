import type { SearchType } from "./types";

/**
 * Client-side validation mirroring docs/API.md. The backend is authoritative —
 * this only gives fast feedback and avoids wasting the user's search quota.
 *
 * - Phone: 10–13 digits, optionally with leading "+", spaces, dashes, dots or parentheses.
 *   After stripping the country code 91 / trunk 0 it must be a 10-digit number.
 * - Loan account number: mirrors backend LOAN_NUMBER_PATTERN ^[A-Za-z0-9][A-Za-z0-9\-/]{4,39}$
 *   (5–40 chars). No wildcards. In "auto" mode a numeric value that isn't a valid phone falls
 *   back to loan, exactly like the backend.
 */

const PHONE_CHARS = /^\+?[\d\s\-().]+$/;
const LOAN_PATTERN = /^[A-Za-z0-9][A-Za-z0-9\-/]{4,39}$/;
const WILDCARDS = /[*%?]/;

export interface ValidationResult {
  ok: boolean;
  type?: "phone" | "loan";
  error?: string;
}

function phoneDigits(raw: string): string {
  return raw.replace(/\D/g, "");
}

export function normalizePhone(raw: string): string | null {
  let d = phoneDigits(raw);
  if (d.length === 12 && d.startsWith("91")) d = d.slice(2);
  else if (d.length === 13 && d.startsWith("091")) d = d.slice(3);
  else if (d.length === 11 && d.startsWith("0")) d = d.slice(1);
  return d.length === 10 ? d : null;
}

function looksLikePhone(raw: string): boolean {
  if (!PHONE_CHARS.test(raw)) return false;
  const n = phoneDigits(raw).length;
  return n >= 10 && n <= 13;
}

function validatePhone(raw: string): ValidationResult {
  if (!PHONE_CHARS.test(raw)) return { ok: false, error: "Phone numbers may only contain digits, +, spaces and dashes." };
  const n = phoneDigits(raw).length;
  if (n < 10) return { ok: false, error: "Enter a full 10-digit mobile number." };
  if (n > 13) return { ok: false, error: "That phone number has too many digits." };
  if (!normalizePhone(raw)) return { ok: false, error: "Enter a 10-digit mobile number, optionally with +91 or a leading 0." };
  return { ok: true, type: "phone" };
}

function validateLoan(raw: string): ValidationResult {
  if (WILDCARDS.test(raw)) return { ok: false, error: "Wildcard and partial searches are not allowed. Enter the exact loan account number." };
  if (/\s/.test(raw)) return { ok: false, error: "Loan account numbers can't contain spaces." };
  if (raw.length < 5) return { ok: false, error: "Loan account number is too short." };
  if (raw.length > 40) return { ok: false, error: "Loan account number is too long." };
  if (!LOAN_PATTERN.test(raw))
    return { ok: false, error: "Enter a valid loan account number (letters, digits, - or /)." };
  return { ok: true, type: "loan" };
}

export function validateQuery(input: string, type: SearchType): ValidationResult {
  const raw = input.trim();
  if (!raw) return { ok: false, error: "Enter a phone number or loan account number." };
  if (type === "phone") return validatePhone(raw);
  if (type === "loan") return validateLoan(raw);
  if (looksLikePhone(raw)) {
    const phone = validatePhone(raw);
    if (phone.ok) return phone;
    const asLoan = validateLoan(raw);
    return asLoan.ok ? asLoan : phone;
  }
  const loan = validateLoan(raw);
  if (loan.ok) return loan;
  if (/^\+?[\d\s\-().]+$/.test(raw)) return validatePhone(raw);
  return loan;
}
