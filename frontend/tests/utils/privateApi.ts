import { UsersService } from "../../src/client"
import { client } from "../../src/client/client.gen"

client.setConfig({
  baseURL: `${process.env.VITE_API_URL}`,
})

// /private/users/ 已删除（EC-001 P0-3），改用公开注册接口创建测试用户
export const createUser = async ({
  email,
  password,
}: {
  email: string
  password: string
}) => {
  const response = await UsersService.registerUser({
    body: {
      email,
      password,
      full_name: "Test User",
    },
  })
  return response.data
}
