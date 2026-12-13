import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [
    react(),
    {
      // SQLAdmin is rendered by the backend and needs stable, same-origin URLs.
      name: 'staff-brand-assets',
      generateBundle() {
        const root = fileURLToPath(new URL('./src/design/assets/', import.meta.url))
        const fonts = readdirSync(root + 'fonts').filter(name =>
          /^golos-text-(cyrillic|latin)(-ext)?-[4-7]00-normal\.woff2$/.test(name),
        )
        for (const path of [
          'admin.css', 'logo-briz.png', 'logo-briz-light.png', 'footer-bg.jpg',
          'fonts/golos-text.css', ...fonts.map(name => 'fonts/' + name),
        ]) {
          this.emitFile({
            type: 'asset',
            fileName: 'brand/' + path.replace(/^fonts\//, ''),
            source: readFileSync(root + path),
          })
        }
      },
    },
  ],
})
