// The browser's `pattern` attribute receives one literal backslash. JSX string
// attributes with doubled slashes rejected valid +1... E.164 numbers.
export const E164_PHONE_PATTERN = String.raw`\+[1-9][0-9]{7,14}`;
export function isE164Phone(value: string): boolean {
  return new RegExp(`^(?:${E164_PHONE_PATTERN})$`).test(value);
}
