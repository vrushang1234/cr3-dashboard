import {
  useId,
  type ButtonHTMLAttributes,
  type ChangeEvent,
  type CSSProperties,
  type ReactElement,
  type ReactNode,
  type Ref,
} from 'react';
import './controls.css';

/* Button ---------------------------------------------------------------------------------- */

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'ghost';
  size?: 'md' | 'sm';
  icon?: ReactNode;
  children?: ReactNode;
  ref?: Ref<HTMLButtonElement>;
}

/** An ordinary click button. Never used for motion: motion uses HoldButton. */
export function Button({
  variant = 'secondary',
  size = 'md',
  icon,
  children,
  className,
  type = 'button',
  ...rest
}: ButtonProps): ReactElement {
  return (
    <button
      type={type}
      className={['btn', `btn--${variant}`, `btn--${size}`, className].filter(Boolean).join(' ')}
      {...rest}
    >
      {icon !== undefined && <span className="btn__icon">{icon}</span>}
      {children !== undefined && <span className="btn__label">{children}</span>}
    </button>
  );
}

/* Toggle ---------------------------------------------------------------------------------- */

export interface ToggleProps {
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  /** Words for the two states; shown next to the switch so state is not shown by position only. */
  onText?: string;
  offText?: string;
}

export function Toggle({
  label,
  checked,
  onChange,
  disabled = false,
  onText = 'On',
  offText = 'Off',
}: ToggleProps): ReactElement {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className="toggle"
      disabled={disabled}
      onClick={() => {
        onChange(!checked);
      }}
    >
      <span className="toggle__label">{label}</span>
      <span className="toggle__track" data-checked={checked ? 'true' : 'false'} aria-hidden="true">
        <span className="toggle__thumb" />
      </span>
      <span className="toggle__state" aria-hidden="true">
        {checked ? onText : offText}
      </span>
    </button>
  );
}

/* Slider ---------------------------------------------------------------------------------- */

export interface SliderProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  decimals?: number;
  disabled?: boolean;
  onChange: (value: number) => void;
}

export function Slider({
  label,
  value,
  min,
  max,
  step = 1,
  unit = '',
  decimals = 0,
  disabled = false,
  onChange,
}: SliderProps): ReactElement {
  const id = useId();
  const fraction = max > min ? (value - min) / (max - min) : 0;
  const text = `${value.toFixed(decimals)}${unit === '' ? '' : ` ${unit}`}`;
  return (
    <div className="slider" data-disabled={disabled ? 'true' : 'false'}>
      <div className="slider__head">
        <label htmlFor={id} className="field-label">
          {label}
        </label>
        <output htmlFor={id} className="slider__value num">
          {text}
        </output>
      </div>
      <input
        id={id}
        type="range"
        className="slider__input"
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={disabled}
        aria-valuetext={text}
        style={
          { '--fill': `${String(Math.min(1, Math.max(0, fraction)) * 100)}%` } as CSSProperties
        }
        onChange={(e: ChangeEvent<HTMLInputElement>) => {
          onChange(Number(e.currentTarget.value));
        }}
      />
    </div>
  );
}

/* Select ---------------------------------------------------------------------------------- */

export interface SelectOption<T extends string> {
  value: T;
  label: string;
  disabled?: boolean;
}

export interface SelectProps<T extends string> {
  label: string;
  value: T;
  options: readonly SelectOption<T>[];
  onChange: (value: T) => void;
  disabled?: boolean;
  /** Hide the label visually (it stays available to assistive technology). */
  hideLabel?: boolean;
}

export function Select<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  hideLabel = false,
}: SelectProps<T>): ReactElement {
  const id = useId();
  return (
    <div className="select">
      <label htmlFor={id} className={hideLabel ? 'visually-hidden' : 'field-label'}>
        {label}
      </label>
      <select
        id={id}
        className="select__input"
        value={value}
        disabled={disabled}
        onChange={(e) => {
          const next = options.find((o) => o.value === e.currentTarget.value);
          if (next !== undefined) onChange(next.value);
        }}
      >
        {options.map((o) => (
          <option key={o.value} value={o.value} disabled={o.disabled}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}

/* SegmentedControl ------------------------------------------------------------------------ */

export interface SegmentedControlProps<T extends string> {
  label: string;
  value: T;
  options: readonly SelectOption<T>[];
  onChange: (value: T) => void;
  disabled?: boolean;
  hideLabel?: boolean;
  size?: 'md' | 'sm';
}

/** A single choice from a few options, built on native radio buttons. */
export function SegmentedControl<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  hideLabel = false,
  size = 'md',
}: SegmentedControlProps<T>): ReactElement {
  const name = useId();
  return (
    <fieldset className={`segmented segmented--${size}`} disabled={disabled}>
      <legend className={hideLabel ? 'visually-hidden' : 'field-label'}>{label}</legend>
      <div className="segmented__options">
        {options.map((o) => (
          <label
            key={o.value}
            className="segmented__option"
            data-checked={o.value === value ? 'true' : 'false'}
          >
            <input
              type="radio"
              name={name}
              value={o.value}
              checked={o.value === value}
              disabled={o.disabled}
              onChange={() => {
                onChange(o.value);
              }}
            />
            <span>{o.label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}
