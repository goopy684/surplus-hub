import { View, Text, FlatList, ActivityIndicator, TouchableOpacity } from "react-native";
import { useChatRooms } from "@repo/core";
import { ChatListItem } from "@repo/ui";
import { useRouter } from "expo-router";

export default function ChatListScreen() {
  const { data, isLoading, error } = useChatRooms();
  const router = useRouter();

  if (isLoading) {
    return (
      <View className="flex-1 justify-center items-center bg-paper">
        <ActivityIndicator size="large" color="#1E3FCC" />
      </View>
    );
  }

  if (error) {
    return (
      <View className="flex-1 justify-center items-center bg-paper">
        <Text className="text-muted-foreground">채팅 목록을 불러오지 못했습니다.</Text>
      </View>
    );
  }

  return (
    <View className="flex-1 bg-paper">
      <View className="flex-row items-center justify-between p-4 pb-2">
        <Text className="text-[22px] font-extrabold tracking-[-0.6px] text-foreground">채팅</Text>
        <TouchableOpacity
          accessibilityRole="button"
          onPress={() => router.push("/payments")}
          className="min-h-[44px] justify-center rounded-btn border border-line bg-surface px-4"
        >
          <Text className="text-sm font-semibold text-foreground">거래 내역</Text>
        </TouchableOpacity>
      </View>
      <FlatList
        data={data?.data}
        keyExtractor={(item) => item.id}
        renderItem={({ item }) => (
          <ChatListItem
            room={item}
            onPress={() => router.push(`/chat/${item.id}`)}
          />
        )}
      />
    </View>
  );
}
