import { useState, type ReactNode } from "react";
import { ActivityIndicator, Text, TextInput, TouchableOpacity, View, type TextInputProps } from "react-native";
import { BANKS, type BankAccountInput } from "@repo/core";
import { Chip } from "../Chip";

export const apiErrorDetail = (error: unknown): string | undefined => {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  return typeof detail === "string" ? detail : undefined;
};

export function Card({ children }: { children: ReactNode }) {
  return <View className="rounded-card border border-line-2 bg-surface p-5">{children}</View>;
}

export function CardTitle({ children }: { children: ReactNode }) {
  return <Text className="text-base font-bold text-ink">{children}</Text>;
}

export function Row({ label, value, strong = false }: { label: string; value: string; strong?: boolean }) {
  return (
    <View className="mt-2.5 flex-row justify-between gap-4">
      <Text className="text-sm text-ink-2">{label}</Text>
      <Text selectable className={`shrink text-right text-ink ${strong ? "text-base font-bold" : "text-sm font-medium"}`}>
        {value}
      </Text>
    </View>
  );
}

export function Button({
  label, onPress, disabled = false, variant = "secondary",
}: {
  label: string;
  onPress: () => void;
  disabled?: boolean;
  variant?: "primary" | "secondary" | "destructive";
}) {
  const primary = variant === "primary";
  return (
    <TouchableOpacity
      accessibilityRole="button"
      accessibilityState={{ disabled }}
      disabled={disabled}
      onPress={onPress}
      className={`items-center justify-center rounded-btn px-4 ${
        primary ? "min-h-[56px] bg-primary" : "min-h-[48px] border border-line bg-surface"
      } ${disabled ? "opacity-50" : ""}`}
    >
      <Text
        className={
          primary
            ? "text-base font-bold text-primary-foreground"
            : `text-sm font-semibold ${variant === "destructive" ? "text-destructive" : "text-ink"}`
        }
      >
        {label}
      </Text>
    </TouchableOpacity>
  );
}

export function Loading() {
  return (
    <View className="flex-1 items-center justify-center bg-canvas py-20">
      <ActivityIndicator accessibilityLabel="불러오는 중" size="large" color="#1E3FCC" />
    </View>
  );
}

export function Notice({ title, body, children }: { title: string; body?: string; children?: ReactNode }) {
  return (
    <Card>
      <Text className="text-center text-base font-bold text-ink">{title}</Text>
      {body ? <Text className="mt-2 text-center text-sm leading-[21px] text-ink-2">{body}</Text> : null}
      {children ? <View className="mt-5 gap-2">{children}</View> : null}
    </Card>
  );
}

export function SandboxBadge() {
  return (
    <View className="rounded-field bg-field px-3 py-2.5">
      <Text className="text-xs leading-[18px] text-ink-2">
        <Text className="font-bold text-ink">테스트 결제</Text> · 실제로 돈이 빠져나가지 않습니다.
      </Text>
    </View>
  );
}

export function Field({ label, ...props }: { label: string } & TextInputProps) {
  return (
    <View>
      <Text className="mb-2 text-sm font-semibold text-ink">{label}</Text>
      <TextInput
        accessibilityLabel={label}
        placeholderTextColor="#8A92A3"
        className={`rounded-field border-[1.5px] border-line bg-surface px-4 text-[15px] text-ink ${
          props.multiline ? "min-h-[110px] py-3" : "h-12"
        }`}
        {...props}
      />
    </View>
  );
}

/** 환불 계좌와 정산 계좌가 함께 쓰는 입력칸 */
export function BankAccountFields({
  value, onChange,
}: {
  value: BankAccountInput;
  onChange: (next: Partial<BankAccountInput>) => void;
}) {
  const [open, setOpen] = useState(!value.bankCode);
  const selected = BANKS.find((bank) => bank.code === value.bankCode);
  return (
    <View className="gap-4">
      <View>
        <Text className="mb-2 text-sm font-semibold text-ink">은행</Text>
        {open || !selected ? (
          <View className="flex-row flex-wrap gap-2">
            {BANKS.map((bank) => (
              <Chip
                key={bank.code}
                label={bank.name}
                selected={bank.code === value.bankCode}
                onPress={() => {
                  onChange({ bankCode: bank.code });
                  setOpen(false);
                }}
              />
            ))}
          </View>
        ) : (
          <Button label={`${selected.name} (바꾸기)`} onPress={() => setOpen(true)} />
        )}
      </View>
      <Field
        label="계좌번호"
        value={value.accountNumber}
        onChangeText={(accountNumber) => onChange({ accountNumber })}
        keyboardType="number-pad"
        autoComplete="off"
      />
      <Field label="예금주" value={value.holderName} onChangeText={(holderName) => onChange({ holderName })} maxLength={50} />
    </View>
  );
}
