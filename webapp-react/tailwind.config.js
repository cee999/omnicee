export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        void: '#05070C',
        panel: '#101622',
        panel2: '#1A2232',
        border: '#242d3d',
        borderBright: '#3a465c',
        emerald: '#19D3A2',
        gold: '#FFB02E',
        coral: '#FF4D6A',
        blue: '#6EA8FF',
        cyan: '#5FD0E6',
        violet: '#B39CFF',
      },
      fontFamily: {
        display: ['"Instrument Sans Variable"', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono Variable"', 'ui-monospace', 'monospace'],
        sans: ['"Instrument Sans Variable"', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
};
