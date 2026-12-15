import Constants from 'expo-constants';
import * as Notifications from 'expo-notifications';
import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { Platform } from 'react-native';

import { apiClient } from '@/src/api/client';

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldPlaySound: true,
    shouldSetBadge: false,
    shouldShowBanner: true,
    shouldShowList: true,
  }),
});

interface AuthContextValue {
  isLoading: boolean;
  isAuthenticated: boolean;
  username: string | null;
  signIn: (username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

async function registerForPushNotificationsSafely(): Promise<void> {
  if (Platform.OS === 'web') {
    return;
  }
  try {
    if (Platform.OS === 'android') {
      await Notifications.setNotificationChannelAsync('default', {
        name: 'Default',
        importance: Notifications.AndroidImportance.MAX,
      });
    }
    const { status: existingStatus } = await Notifications.getPermissionsAsync();
    let finalStatus = existingStatus;
    if (existingStatus !== 'granted') {
      const req = await Notifications.requestPermissionsAsync();
      finalStatus = req.status;
    }
    if (finalStatus !== 'granted') {
      return;
    }
    const projectId =
      Constants.expoConfig?.extra?.eas?.projectId ?? Constants.easConfig?.projectId;
    const tokenResult = projectId
      ? await Notifications.getExpoPushTokenAsync({ projectId })
      : await Notifications.getExpoPushTokenAsync();
    const platform = Platform.OS === 'ios' ? 'ios' : 'android';
    await apiClient.registerPushToken(tokenResult.data, platform);
  } catch {
    // Gracefully skip on simulators/emulators or unconfigured EAS projectId
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isLoading, setIsLoading] = useState(true);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [username, setUsername] = useState<string | null>(null);

  const signOut = useCallback(async () => {
    await apiClient.clearTokens();
    setIsAuthenticated(false);
    setUsername(null);
  }, []);

  useEffect(() => {
    apiClient.setUnauthorizedHandler(() => {
      setIsAuthenticated(false);
      setUsername(null);
    });
    (async () => {
      try {
        const stored = await apiClient.getStoredSession();
        if (stored.accessToken) {
          setIsAuthenticated(true);
          setUsername(stored.username);
        }
      } finally {
        setIsLoading(false);
      }
    })();
    return () => apiClient.setUnauthorizedHandler(undefined);
  }, []);

  const signIn = useCallback(async (user: string, pass: string) => {
    const tokens = await apiClient.login(user, pass);
    setIsAuthenticated(true);
    setUsername(tokens.username);
    void registerForPushNotificationsSafely();
  }, []);

  return (
    <AuthContext.Provider
      value={{
        isLoading,
        isAuthenticated,
        username,
        signIn,
        signOut,
      }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
