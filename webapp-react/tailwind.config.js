export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        void: '#0B1A22',
        panel: '#112630',
        panel2: '#17323E',
        border: '#24434F',
        borderBright: '#37606E',
        emerald: '#56C7A8',
        gold: '#E3B04B',
        coral: '#EE7566',
        blue: '#7DA6D6',
        cyan: '#6FC4D4',
        violet: '#A99BD8',
      },
      fontFamily: {
        display: ['"Newsreader Variable"', 'Georgia', 'serif'],
        mono: ['"Instrument Sans Variable"', 'system-ui', 'sans-serif'],
        sans: ['"Instrument Sans Variable"', 'system-ui', 'sans-serif'],
      },
    },
  },
  plugins: [],
};
