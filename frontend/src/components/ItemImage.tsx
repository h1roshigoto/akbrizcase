import { useState } from 'react'
import type { CatalogCard } from '../api/types'
import { Icon } from './Icon'

function serviceIconName(name: string) {
  const lower = name.toLowerCase()
  if (lower.includes('транспорт') || lower.includes('достав'))
    return 'service-transport' as const
  if (lower.includes('демонтаж')) return 'service-dismantle' as const
  if (lower.includes('монтаж')) return 'service-install' as const
  if (lower.includes('диагностик')) return 'service-diagnostics' as const
  if (lower.includes('ремонт') || lower.includes('обслуж'))
    return 'service-repair' as const
  return 'service' as const
}

export function ItemImage({ item }: { item: CatalogCard }) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  // This exact SKU has a presentation override, independent of its commercial data.
  const onRequest = item.kind === 'product' && item.sku === 'ЯИУШ.301421.011-02'
  const service = item.kind === 'service'
  // Only accept the contracted same-origin image path belonging to this item.
  const url = item.image_url
  const safe =
    url?.startsWith(`/api/v1/catalog/items/${item.id}/image/`) &&
    /^\/api\/v1\/catalog\/items\/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\/image\/[0-9a-f]{64}\.(?:jpg|png)$/.test(
      url,
    )
  return (
    <div className={`item-image ${item.kind}`}>
      {onRequest ? (
        <div className="on-request-illustration" role="img" aria-label="На заказ">
          На заказ
        </div>
      ) : url && safe && failedUrl !== url ? (
        <img
          key={url}
          src={url}
          alt={item.name}
          loading="lazy"
          onError={() => setFailedUrl(url)}
        />
      ) : service ? (
        <div className="image-placeholder service-illustration" role="img" aria-label="Сервисная услуга">
          <Icon name={serviceIconName(item.name)} />
        </div>
      ) : (
        <div
          className="image-placeholder"
          role="img"
          aria-label="Изображение отсутствует"
        >
          <Icon name="box" />
          <span>Оборудование и детали</span>
          <small>Изображение отсутствует</small>
        </div>
      )}
    </div>
  )
}
