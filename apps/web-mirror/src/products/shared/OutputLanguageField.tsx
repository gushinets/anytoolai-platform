import { Select } from "@anytoolai/shared-ui";
import { FieldErrorMessage } from "../../components/FieldErrorMessage";
import type { FieldError } from "../runtime/fieldValidation";
import {
  isExplicitOutputLanguage,
  OUTPUT_LANGUAGE_NAMES,
  OUTPUT_LANGUAGES,
  type ExplicitOutputLanguage,
} from "./outputLanguages";

export const AUTO_LANGUAGE = "auto";
export type OutputLanguage = typeof AUTO_LANGUAGE | ExplicitOutputLanguage;

export function isOutputLanguage(value: unknown): value is OutputLanguage {
  return value === AUTO_LANGUAGE || isExplicitOutputLanguage(value);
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
  error?: FieldError;
  errorClassName?: string;
};

export function OutputLanguageField({ id, label, autoLabel, help, value, disabled, onChange, className, helpClassName, error, errorClassName }: Props) {
  return (
    <div className={className}>
      <label htmlFor={id}>{label}</label>
      <Select id={id} value={value} disabled={disabled} aria-invalid={Boolean(error)} aria-describedby={error ? `${id}-help ${id}-error` : `${id}-help`}
        onChange={(event) => {
          if (isOutputLanguage(event.target.value)) onChange(event.target.value);
        }}>
        <option value={AUTO_LANGUAGE}>{autoLabel}</option>
        {OUTPUT_LANGUAGES.map(code => <option key={code} value={code} lang={code}>{OUTPUT_LANGUAGE_NAMES[code]}</option>)}
      </Select>
      <p id={`${id}-help`} className={helpClassName}>{help}</p>
      <FieldErrorMessage id={`${id}-error`} className={errorClassName} label={label} error={error} />
    </div>
  );
}
