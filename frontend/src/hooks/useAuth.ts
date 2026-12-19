import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "@tanstack/react-router"

import {
  type Body_login_login_access_token as AccessToken,
  LoginService,
  type UserPublic,
  type UserRegister,
  UsersService,
} from "@/client"
import { handleError } from "@/utils"
import useCustomToast from "./useCustomToast"

const AUTH_PRESENT_COOKIE = "auth_present"

// 后端在登录时写入非 httpOnly 的 auth_present 标记，仅用于前端路由守卫；
// 真正的凭证在 httpOnly Cookie 中，JS 无法读取
const isLoggedIn = () => {
  return document.cookie
    .split("; ")
    .some((item) => item.startsWith(`${AUTH_PRESENT_COOKIE}=`))
}

const clearAuthPresentCookie = () => {
  document.cookie = `${AUTH_PRESENT_COOKIE}=; Max-Age=0; path=/`
}

const useAuth = () => {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { showErrorToast } = useCustomToast()

  const { data: user } = useQuery<UserPublic | null, Error>({
    queryKey: ["currentUser"],
    queryFn: async () => (await UsersService.readUserMe()).data,
    enabled: isLoggedIn(),
    staleTime: 5 * 60 * 1000,
    refetchOnWindowFocus: false,
  })

  const signUpMutation = useMutation({
    mutationFn: (data: UserRegister) =>
      UsersService.registerUser({ body: data }),
    onSuccess: () => {
      navigate({ to: "/login" })
    },
    onError: handleError.bind(showErrorToast),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["users"] })
    },
  })

  const login = async (data: AccessToken) => {
    await LoginService.loginAccessToken({
      body: data,
    })
  }

  const loginMutation = useMutation({
    mutationFn: login,
    onSuccess: () => {
      navigate({ to: "/" })
    },
    onError: handleError.bind(showErrorToast),
  })

  const logout = async () => {
    try {
      await LoginService.logout()
    } finally {
      clearAuthPresentCookie()
      queryClient.removeQueries({ queryKey: ["currentUser"] })
      navigate({ to: "/login" })
    }
  }

  return {
    signUpMutation,
    loginMutation,
    logout,
    user,
  }
}

export { isLoggedIn }
export default useAuth
