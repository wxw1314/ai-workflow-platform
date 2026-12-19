import { createFileRoute } from "@tanstack/react-router"
import { ProductList } from "@/components/Products/ProductList"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/products")({
  component: ProductsPage,
  head: () => ({ meta: [{ title: "商品与销售" }] }),
})

function ProductsPage() {
  const { user } = useAuth()
  return user ? (
    <ProductList key={user.id} ownerId={user.id} />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}
