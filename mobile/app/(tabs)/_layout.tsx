import { Tabs } from 'expo-router';
import { SymbolView } from 'expo-symbols';
import React from 'react';
import { Pressable, Text } from 'react-native';

import { useAuth } from '@/src/auth/AuthContext';

export default function TabLayout() {
  const { signOut } = useAuth();

  return (
    <Tabs
      screenOptions={{
        tabBarActiveTintColor: '#0F4C81',
        tabBarInactiveTintColor: '#64748B',
        headerStyle: { backgroundColor: '#0F4C81' },
        headerTintColor: '#FFFFFF',
        headerTitleStyle: { fontWeight: '700' },
        headerRight: () => (
          <Pressable onPress={() => void signOut()} style={{ marginRight: 14 }}>
            <Text style={{ color: '#E2E8F0', fontSize: 13, fontWeight: '600' }}>Sign Out</Text>
          </Pressable>
        ),
      }}>
      <Tabs.Screen
        name="map"
        options={{
          title: 'Live Map',
          tabBarIcon: ({ color }) => (
            <SymbolView
              name={{ ios: 'map.fill', android: 'map', web: 'map' }}
              tintColor={color}
              size={22}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="reports"
        options={{
          title: 'Reports',
          tabBarIcon: ({ color }) => (
            <SymbolView
              name={{ ios: 'chart.bar.doc.horizontal.fill', android: 'assessment', web: 'assessment' }}
              tintColor={color}
              size={22}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="fleet"
        options={{
          title: 'Fleet',
          tabBarIcon: ({ color }) => (
            <SymbolView
              name={{ ios: 'truck.box.fill', android: 'local_shipping', web: 'local_shipping' }}
              tintColor={color}
              size={22}
            />
          ),
        }}
      />
      <Tabs.Screen
        name="geofences"
        options={{
          title: 'Geofences',
          tabBarIcon: ({ color }) => (
            <SymbolView
              name={{ ios: 'mappin.and.ellipse', android: 'place', web: 'place' }}
              tintColor={color}
              size={22}
            />
          ),
        }}
      />
    </Tabs>
  );
}
