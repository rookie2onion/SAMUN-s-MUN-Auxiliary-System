/** @type {import('tailwindcss').Config} */
export default {
  content: [
    './index.html',
    './src/**/*.{vue,js,ts,jsx,tsx}',
  ],
  theme: {
    extend: {
      colors: {
        // MUN Submission Form design tokens
        'mun': {
          'bg':        '#0B0A0B',
          'card':      '#131012',
          'input':     '#1A1416',
          'border':    '#33282A',
          'accent':    '#A03841',
          'accent-2':  '#C0545D',
          'accent-3':  '#E8B4B8',
          'muted':     '#8A8A8A',
        },
      },
      fontFamily: {
        sans: ['Inter', 'PingFang SC', 'Microsoft YaHei', 'sans-serif'],
      },
    },
  },
  plugins: [],
}
