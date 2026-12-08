import { Select } from "@anytoolai/shared-ui";
import { LOCALES, LOCALE_NAMES, type Locale } from "../../i18n";

export const AUTO_LANGUAGE = "auto";
export type OutputLanguage = typeof AUTO_LANGUAGE | Locale;

export function isOutputLanguage(value: unknown): value is OutputLanguage {
  return value === AUTO_LANGUAGE || (typeof value === "string" && (LOCALES as readonly string[]).includes(value));
}

type Props = {
  id: string;
  label: string;
  autoLabel: string;
  help: string;
  value: OutputLanguage;
  disabled: boolean;
  onChange: (value: OutputLanguage) => void;
  className: string;
  helpClassName: string;
};

export function OutputLanguageField({ id, label, autoLabel, help, value, disabled, onChange, className, helpClassName }: Props) {
  return (
    <div className={className}>
      <label htmlFor={id}>{label}</label>
      <Select id={id} value={value} disabled={disabled} aria-describedby={`${id}-help`}
        onChange={(event) => {
          if (isOutputLanguage(event.target.value)) onChange(event.target.value);
        }}>
        <option value={AUTO_LANGUAGE}>{autoLabel}</option>
        {LOCALES.map(code => <option key={code} value={code}>{LOCALE_NAMES[code]}</option>)}
      </Select>
      <p id={`${id}-help`} className={helpClassName}>{help}</p>
    </div>
  );
}
