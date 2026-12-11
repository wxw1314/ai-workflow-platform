import { createFileRoute } from "@tanstack/react-router"
import { ProductDetail } from "@/components/Products/ProductDetail"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/products_/$productId")({
  component: ProductPage,
  head: () => ({ meta: [{ title: "商品详情" }] }),
})

function ProductPage() {
  const { productId } = Route.useParams()
  const { user } = useAuth()
  return user ? (
    <ProductDetail
      key={`${user.id}/${productId}`}
      ownerId={user.id}
      productId={productId}
    />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}
